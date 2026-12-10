from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.custom_storyboard import PROMPT_ADMISSION_LIMIT, pending_outlines
from app.jobs import Job, jobs
from app.models import DigitalHumanModel, GenerationJobModel, ProjectModel, ProjectTaskModel, StoryboardLineCastModel, StoryboardLineModel, UserModel
from app.project_access import owned_line, owned_task
from app.story_bible import STORY_BIBLE_VERSION
from app.storyboard_prompts.contract import PROMPT_VERSION, SCHEMA_VERSION
from app.storyboards.characters import _identity_only_human
from app.storyboards.execution import run_storyboard_job
from app.storyboards.line_read import line_json
from app.token_usage import normalize_usage
from app.usage_quota import consume_daily_quota


def _compact_storyboard_line_context(task: ProjectTaskModel, lines: list[StoryboardLineModel], line: StoryboardLineModel) -> dict[str, Any]:
    """逐镜模型只接收当前场景与相邻镜头，避免每一镜重复发送整部 story bible。"""
    config = dict(task.storyboard_config or {})
    bible = dict(config.get("storyBible") or {})
    shots = list(bible.get("shots") or [])
    scene_plan = list(bible.get("scenePlan") or [])
    current_outline = dict(line.shot_options or {})
    scene_index = current_outline.get("sceneIndex")
    current_scene = next((item for item in scene_plan if item.get("sceneIndex") == scene_index), None)
    position = next((index for index, item in enumerate(lines) if item.id == line.id), 0)
    start, end = max(0, position - 2), min(len(lines), position + 3)

    def compact_shot(item: dict[str, Any]) -> dict[str, Any]:
        return {
            key: item.get(key)
            for key in (
                "index",
                "shotType",
                "intent",
                "characterAction",
                "emotionalFocus",
                "cameraPurpose",
                "sceneIndex",
                "locationId",
                "requiredCharacterIds",
                "wardrobeByCharacter",
            )
            if item.get(key) not in (None, "", [], {})
        }

    timeline = [{"index": item.sort_order, "lyrics": item.lyrics, "start": item.start_time, "end": item.end_time} for item in lines[start:end]]
    return {
        "songId": config.get("songId"),
        "songEmotion": config.get("songEmotion"),
        "globalVisual": bible.get("globalVisual"),
        "currentScene": current_scene,
        "continuity": {
            "visual": bible.get("visualContinuity"),
            "character": bible.get("characterPolicy"),
            "technical": bible.get("technicalPolicy"),
        },
        "timelineWindow": timeline,
        "shotWindow": [compact_shot(dict(item)) for item in shots[start:end]],
        "overallRequirement": task.extra_requirement,
    }


async def _running_line_count(db: AsyncSession, user_id: str) -> int:
    return int(
        (
            await db.execute(
                select(func.count(StoryboardLineModel.id))
                .join(ProjectTaskModel, StoryboardLineModel.project_task_id == ProjectTaskModel.id)
                .join(ProjectModel, ProjectTaskModel.project_id == ProjectModel.id)
                .where(
                    ProjectModel.user_id == user_id,
                    ProjectModel.deleted_at.is_(None),
                    ProjectTaskModel.deleted_at.is_(None),
                    StoryboardLineModel.deleted_at.is_(None),
                    StoryboardLineModel.generation_status == "running",
                )
            )
        ).scalar_one()
    )


async def _enqueue_storyboard_line(db, task, line, lines, force, user, *, prepaid_selection: dict | None = None):
    if task.storyboard_type == "ass" and (line.shot_options or {}).get("outlineStatus") in {"pending", "failed"}:
        raise HTTPException(422, "该分镜所在场景段尚未生成大纲，请先生成分镜大纲")
    if line.generation_status == "running":
        raise HTTPException(409, "该分镜正在生成")
    # 单账号并行上限：统计该用户全部子项目中处于 running 的提示词生成行数，达到 100 拒绝受理
    line_cast = list(
        (
            await db.execute(
                select(StoryboardLineCastModel)
                .where(StoryboardLineCastModel.storyboard_line_id == line.id, StoryboardLineCastModel.deleted_at.is_(None))
                .order_by(StoryboardLineCastModel.sort_order)
            )
        )
        .scalars()
        .all()
    )
    planned_role_ids = [item.digital_human_id for item in line_cast]
    # 大纲已经固定本镜出演人物，逐镜生成不再发送整部片的全部阵容。
    allowed_ids = planned_role_ids
    human_models = list(
        (await db.execute(select(DigitalHumanModel).where(DigitalHumanModel.id.in_(allowed_ids) if allowed_ids else False, DigitalHumanModel.deleted_at.is_(None)))).scalars().all()
    )
    human_by_id = {item.id: item for item in human_models}
    allowed_humans = [_identity_only_human(human) for human_id in allowed_ids if (human := human_by_id.get(human_id))]
    current = {
        "id": line.id,
        "index": line.sort_order,
        "lyrics": line.lyrics,
        "start": line.start_time,
        "end": line.end_time,
        "shotType": line.shot_type,
        "plannedDuration": line.planned_duration,
        "plannedDigitalHumanIds": planned_role_ids,
        "outline": line.shot_options,
    }
    full_context = _compact_storyboard_line_context(task, lines, line)
    context_hash = hashlib.sha256(
        json.dumps(
            {
                "promptVersion": PROMPT_VERSION,
                "schemaVersion": SCHEMA_VERSION,
                "storyBibleVersion": STORY_BIBLE_VERSION,
                "model": settings.llm_model,
                "temperature": 0.2,
                "current": current,
                "full": full_context,
                "cast": allowed_humans,
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode()
    ).hexdigest()
    if not force and line.generation_status == "succeeded" and line.prompt_context_hash == context_hash:
        return await line_json(db, line, [item.digital_human_id for item in line_cast])
    if prepaid_selection is None:
        await consume_daily_quota(db, user_id=user.id, category="chat", commit=False)
    line.generation_status, line.generation_error = "running", None
    line.generation_attempt += 1
    queued = await jobs.enqueue(
        db,
        "storyboard_line",
        {
            "source": task.storyboard_type,
            "current": current,
            "full_context": full_context,
            "allowed_humans": allowed_humans,
            "context_hash": context_hash,
            "_provider": "internal",
            **({"_managedStoryboard": True} if prepaid_selection is not None else {}),
        },
        user_id=user.id,
        project_id=task.project_id,
        project_task_id=task.id,
        storyboard_line_id=line.id,
        text_model_selection=prepaid_selection,
    )
    queued.idempotency_key = f"storyboard:{line.id}:{context_hash}"
    persisted_job = await db.get(GenerationJobModel, queued.id)
    if persisted_job:
        persisted_job.attempt = line.generation_attempt
        persisted_job.idempotency_key = queued.idempotency_key
    return queued


async def _finish_storyboard_submission(db, user, queued):
    if isinstance(queued, dict):
        return queued
    if settings.job_execution_mode == "worker":
        await jobs.dispatch(queued, run_storyboard_job)
        return queued.public()
    # 本地 inline 也通过同一持久化 runner 执行，保证两种模式拥有一致的落库和恢复语义。
    await jobs.run_claimed(queued, run_storyboard_job)
    if queued.status != "succeeded":
        raise HTTPException(502, f"单条分镜生成失败：{queued.error}")
    fresh = await owned_line(db, user.id, queued.storyboard_line_id)
    await db.refresh(fresh)
    response = await line_json(db, fresh, list((queued.result or {}).get("digitalHumanIds") or ((queued.request or {}).get("current") or {}).get("plannedDigitalHumanIds") or []))
    await db.commit()  # Release the read transaction before the next inline batch item calls a model.
    normalized = normalize_usage((queued.result or {}).get("usage"))
    response["usage"] = {key: normalized[key] for key in ("inputTokens", "outputTokens", "cachedInputTokens", "totalTokens")}
    return response


async def _submit_storyboard_lines(db, task_id, line_ids, force, user, *, batch=False):
    # Serialize a user's admission across single and batch endpoints. Lock before loading snapshots.
    await db.execute(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    task = await owned_task(db, user.id, task_id)
    lines = list(
        (
            await db.execute(
                select(StoryboardLineModel)
                .where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None))
                .order_by(StoryboardLineModel.sort_order, StoryboardLineModel.id)
            )
        )
        .scalars()
        .all()
    )
    by_id = {line.id: line for line in lines}
    if any(line_id not in by_id for line_id in line_ids):
        raise HTTPException(404, "分镜不存在或不属于指定子项目")
    if await db.scalar(
        pending_outlines()
        .with_only_columns(GenerationJobModel.id)
        .where(GenerationJobModel.project_task_id == task_id, GenerationJobModel.user_id == user.id, GenerationJobModel.status.in_(("queued", "running", "succeeded")))
        .limit(1)
    ):
        raise HTTPException(409, "后台正在提交本组初次提示词，请等待当前批次完成")
    if await _running_line_count(db, user.id) + len(line_ids) > PROMPT_ADMISSION_LIMIT:
        raise HTTPException(429, "同时进行的提示词生成已达上限（100 条），请等待部分完成后再试")
    accepted = [await _enqueue_storyboard_line(db, task, by_id[line_id], lines, force, user) for line_id in line_ids]
    await db.commit()
    results = []
    for item in accepted:
        try:
            results.append(await _finish_storyboard_submission(db, user, item))
        except HTTPException:
            if not batch or not isinstance(item, Job):
                raise
            results.append(item.public())
    return results
