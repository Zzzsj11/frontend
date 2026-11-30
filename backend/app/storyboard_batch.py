"""Atomic, replayable creation of server-managed general storyboard batches."""

import asyncio
import hashlib
import uuid
from dataclasses import dataclass

from fastapi import HTTPException, Request
from sqlalchemy import insert, select, update

from .agent_attribution import current_agent_attribution, current_test_run_id, require_generation_attribution
from .config import settings
from .database import session_factory
from .generation_preferences import apply_media_preference
from .jobs import jobs
from .models import GenerationJobModel, ProjectModel, ProjectTaskModel, StoryboardLineModel, UserModel
from .redis_store import notify_worker
from .schemas import VideoGenerationCreate
from .video_requests import compile_video_snapshot, validate_h3_mode_inputs, validate_video_references
from .worker_queues import queue_for

_inline_runs = set()


async def validate_batch_attribution(request: Request, compact: bool = False):
    if compact:
        await require_generation_attribution(request)


def creation_line(line):
    return {
        "id": line.id,
        "shotType": line.shot_type,
        "plannedDuration": line.planned_duration,
        "scenePrompt": line.scene_prompt,
        "shotPrompt": line.shot_prompt,
        "digitalHumanIds": [],
        "shotOptions": line.shot_options,
        "generationStatus": line.generation_status,
    }


def creation_response(results, compact):
    if not compact:
        return {**results[0], "tasks": results, "groupCount": len(results)}
    summaries = [{key: item[key] for key in ("taskId", "projectId", "title", "status")} | {"lines": [], "cast": []} for item in results]
    return {**results[0], "tasks": summaries, "groupCount": len(results), "serverManaged": True}


@dataclass
class StoryboardBatch:
    task_ids: list[str]
    digest: str
    id: str
    project_id: str
    kind: str

    @classmethod
    async def begin(cls, db, user_id, project_id, kind, key, payload):
        if not key or len(key) > 160:
            raise HTTPException(422, "批量创建须提供长度为 1–160 的 Idempotency-Key")
        await db.scalar(select(UserModel).where(UserModel.id == user_id).with_for_update().execution_options(populate_existing=True))
        project = await db.scalar(
            select(ProjectModel.id)
            .where(
                ProjectModel.id == project_id,
                ProjectModel.user_id == user_id,
                ProjectModel.deleted_at.is_(None),
            )
            .with_for_update()
        )
        if project is None:
            raise HTTPException(404, "项目不存在")
        namespace = uuid.uuid5(uuid.NAMESPACE_URL, f"mv/storyboard/{user_id}/{project_id}/{kind}")
        batch_id = uuid.uuid5(namespace, key)
        task_ids = ["task-" + uuid.uuid5(batch_id, str(i)).hex for i in range(payload.group_count)]
        return cls(task_ids, hashlib.sha256(payload.model_dump_json().encode()).hexdigest(), batch_id.hex, project_id, kind)

    async def replay(self, db):
        scope = select(ProjectTaskModel).where(ProjectTaskModel.project_id == self.project_id, ProjectTaskModel.storyboard_type == self.kind)
        first = await db.scalar(scope.where(ProjectTaskModel.id == self.task_ids[0]))
        if first is None:
            return None
        if (first.storyboard_config or {}).get("creationRequestDigest") != self.digest:
            raise HTTPException(409, "同一批次标识不能用于不同的生成参数")
        tasks = (await db.scalars(scope.where(ProjectTaskModel.id.in_(self.task_ids), ProjectTaskModel.deleted_at.is_(None)))).all()
        if len(tasks) != len(self.task_ids):
            raise HTTPException(409, "原批次包含已删除的子项目，请刷新项目列表")
        by_id = {task.id: task for task in tasks}
        results = [
            {"taskId": task_id, "projectId": first.project_id, "title": by_id[task_id].title, "status": by_id[task_id].status, "lines": [], "cast": []} for task_id in self.task_ids
        ]
        first_lines = (
            await db.scalars(
                select(StoryboardLineModel)
                .where(StoryboardLineModel.project_task_id == first.id, StoryboardLineModel.deleted_at.is_(None))
                .order_by(StoryboardLineModel.sort_order)
            )
        ).all()
        results[0].update(
            lines=[creation_line(line) for line in first_lines],
            cast=first.storyboard_config.get("digital_human_ids", []),
            totalDuration=first.storyboard_config.get("total_duration"),
            storyboardConfig=first.storyboard_config,
        )
        return creation_response(results, True)


async def random_video_templates(db, user, payload, model, provider, durations, shot_types, prompts):
    """Compile once per distinct position; copies below bind user-owned task and line IDs."""
    probe = VideoGenerationCreate(model=model.code, ratio=payload.ratio, resolution=payload.resolution, prompt=prompts[shot_types[0]], duration=int(durations[0]))
    await apply_media_preference(db, user.id, "video", probe)
    if probe.model != model.code:
        raise HTTPException(409, "视频模型偏好已改变，请刷新后重新提交")
    templates = []
    for index, (duration, shot_type) in enumerate(zip(durations, shot_types, strict=True)):
        item = probe.model_copy(update={"duration": int(duration), "prompt": prompts[shot_type]})
        validate_video_references(item, model.capabilities or {})
        if (model.capabilities or {}).get("h3Modes"):
            validate_h3_mode_inputs(item)
        submitted = item.model_dump(mode="json", exclude={"request_id", "require_requested_route"})
        templates.append(
            compile_video_snapshot(
                item,
                model,
                provider,
                original_input={**submitted, "channel": None},
                submission_input=submitted,
                identity_indices=set(),
                storyboard_type="general_random",
                shot_type=shot_type,
                shot_index=index,
            )
        )
    return templates


async def insert_random_videos(db, user_id, task, lines, templates):
    origin, name, run_id = current_agent_attribution()
    rows = []
    for line, template in zip(lines, templates, strict=True):
        binding = {"project_task_id": task.id, "storyboard_line_id": line.id}
        request = {
            **template,
            **binding,
            "request_id": f"random-initial-{task.id}-{line.id}",
            "_serverManagedBatch": True,
            "_originalSubmissionInput": {**template["_originalSubmissionInput"], **binding},
            "_submissionInput": {**template["_submissionInput"], **binding},
        }
        rows.append(
            {
                "id": "job-" + line.id,
                "kind": "video",
                "user_id": user_id,
                "project_id": task.project_id,
                **binding,
                "request": request,
                "generation_origin": origin,
                "agent_name": name,
                "agent_run_id": run_id,
                "test_run_id": current_test_run_id(),
            }
        )
    # Flush line FKs first; the complete batch remains invisible until the caller commits.
    await db.flush()
    await db.execute(insert(GenerationJobModel), rows)
    return [row["id"] for row in rows]


async def dispatch_random_batch(job_ids, template):
    if settings.job_execution_mode == "worker":
        await notify_worker(queue_for("video", template))
        return

    await dispatch_inline_videos(job_ids)


async def dispatch_inline_videos(job_ids):
    from .worker import _runner

    remaining = iter(job_ids)

    async def run_pending():
        for job_id in remaining:
            # Fence simultaneous inline startup recovery. Ownership may transfer while the
            # job is completely unsubmitted; the running transition and provider submission
            # both check this token before an external call can be made.
            owner = "inline-batch-" + uuid.uuid4().hex
            async with session_factory.begin() as db:
                row = await db.scalar(
                    update(GenerationJobModel)
                    .where(
                        GenerationJobModel.id == job_id,
                        GenerationJobModel.kind == "video",
                        GenerationJobModel.status == "queued",
                        GenerationJobModel.phase == "queued",
                        GenerationJobModel.deleted_at.is_(None),
                        GenerationJobModel.provider_task_id.is_(None),
                        GenerationJobModel.idempotency_key.is_(None),
                    )
                    .values(worker_id=owner)
                    .returning(GenerationJobModel)
                )
                if row is None:
                    continue
                job = jobs._from_model(row)
            await jobs.run_claimed(job, _runner(job))

    for _ in range(min(len(job_ids), 8)):
        task = asyncio.create_task(run_pending())
        _inline_runs.add(task)
        task.add_done_callback(_inline_runs.discard)
