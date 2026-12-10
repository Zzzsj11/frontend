"""Durable prompt admission for multi-group custom storyboards."""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .agent_attribution import attribution_context
from .config import settings
from .database import session_factory
from .generation_preferences import read_selection, snapshot_text_selection
from .jobs import Job, jobs
from .models import DigitalHumanModel, GenerationJobModel, ProjectModel, ProjectTaskModel, StoryboardLineModel, UserModel, utcnow
from .redis_store import notify_worker
from .usage_quota import consume_daily_quota
from .worker_queues import MANAGED_STORYBOARD_QUEUE

logger = logging.getLogger(__name__)
PROMPT_ADMISSION_LIMIT = 100


async def reserve_custom_batch_quota(db: AsyncSession, user: UserModel, groups: int, shots: int) -> dict:
    """Accept the initial outlines and their exact number of prompts in the creation transaction."""
    selection = await read_selection(db, user.id, "text")
    outline = await snapshot_text_selection(db, user.id, "general_outline", selection=selection)
    line = outline if selection else await snapshot_text_selection(db, user.id, "storyboard_line", selection=selection)
    await consume_daily_quota(db, user_id=user.id, category="chat", count=groups * (1 + shots), commit=False)
    return {"outline": outline, "line": line}


async def enqueue_custom_outline(db: AsyncSession, task: ProjectTaskModel, user: UserModel, humans: list[DigitalHumanModel], line_ids: list[str], text_models: dict) -> Job:
    from .storyboards.characters import _identity_only_human

    job = await jobs.enqueue(
        db,
        "general_outline",
        {
            "_provider": "internal",
            "selected_humans": [_identity_only_human(human) for human in humans],
            "_managedStoryboard": True,
            "initialLinesPending": True,
            "initialLineIds": line_ids,
            "initialLineModel": text_models["line"],
        },
        user_id=user.id,
        project_id=task.project_id,
        project_task_id=task.id,
        text_model_selection=text_models["outline"],
    )
    progress = {"phase": "generating", "shotsDone": 0, "shotsTotal": len(line_ids), "startedAt": utcnow().isoformat(), "jobId": job.id}
    task.storyboard_config = {**(task.storyboard_config or {}), "serverManaged": True, "outlineProgress": progress}
    task.status = "outlining"
    return job


def pending_outlines():
    row = GenerationJobModel
    return select(row).where(row.kind == "general_outline", row.deleted_at.is_(None), row.request["initialLinesPending"].as_boolean().is_(True))


async def admit_custom_lines(user_id: str) -> int:
    """Atomically consume one slice of an original server-issued outline manifest."""
    from .storyboards.line_admission import _enqueue_storyboard_line, _running_line_count

    row = GenerationJobModel
    admitted = []
    async with session_factory.begin() as db:
        user = await db.scalar(select(UserModel).where(UserModel.id == user_id, UserModel.deleted_at.is_(None), UserModel.status == "active").with_for_update())
        if user is None:
            return 0
        parent = await db.scalar(pending_outlines().where(row.user_id == user_id, row.status == "succeeded").order_by(row.created_at, row.id).limit(1))
        if parent is None:
            return 0
        task = await db.scalar(
            select(ProjectTaskModel)
            .join(ProjectModel)
            .where(
                ProjectTaskModel.id == parent.project_task_id,
                ProjectTaskModel.deleted_at.is_(None),
                ProjectModel.id == parent.project_id,
                ProjectModel.user_id == user_id,
                ProjectModel.deleted_at.is_(None),
            )
            .with_for_update(of=ProjectTaskModel)
        )
        # Deletion locks the task before its jobs. The user lock serializes
        # manifest selection; lock the job only after taking the task lock.
        await db.refresh(parent, with_for_update=True)
        if parent.deleted_at is not None:
            return 0
        request = dict(parent.request)
        remaining = set(request["initialLineIds"])
        if task is None:
            remaining.clear()
        else:
            available = PROMPT_ADMISSION_LIMIT - await _running_line_count(db, user_id)
            if available <= 0:
                return 0
            lines = list(
                await db.scalars(
                    select(StoryboardLineModel)
                    .where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None))
                    .order_by(StoryboardLineModel.sort_order, StoryboardLineModel.id)
                )
            )
            targets = [line for line in lines if line.id in remaining and line.generation_status == "pending"]
            remaining = {line.id for line in targets[available:]}
            with attribution_context(parent.generation_origin, parent.agent_name, parent.agent_run_id, parent.test_run_id):
                for line in targets[:available]:
                    job = await _enqueue_storyboard_line(db, task, line, lines, False, user, prepaid_selection=request["initialLineModel"])
                    admitted.append(job)
        parent.request = {**request, "initialLineIds": sorted(remaining), "initialLinesPending": bool(remaining)}
    if admitted:
        await wake_managed_storyboard("storyboard_line")
    return len(admitted)


async def wake_managed_storyboard(kind: str) -> None:
    queue = kind if settings.job_execution_mode == "worker" else MANAGED_STORYBOARD_QUEUE
    await notify_worker(queue)


async def serve() -> None:
    if settings.job_execution_mode == "worker":
        await _admission_loop()
        return

    # The API owns local inline execution. Use the same durable claim/heartbeat
    # protocol as the remote worker so committed work survives a process crash.
    from .worker import serve as serve_worker

    stop = asyncio.Event()
    async with asyncio.TaskGroup() as tasks:
        worker = tasks.create_task(serve_worker(("general_outline", "storyboard_line"), (), settings.text_generation_concurrency, MANAGED_STORYBOARD_QUEUE, stop=stop))
        try:
            await _admission_loop()
        finally:
            stop.set()
            await worker


async def _admission_loop() -> None:
    """Resume committed manifests after API restarts; Workers own actual model execution."""
    while True:
        try:
            row = GenerationJobModel
            async with session_factory() as db:
                owners = list(await db.scalars(pending_outlines().with_only_columns(row.user_id).where(row.status == "succeeded").distinct()))
            for owner in owners:
                try:
                    await admit_custom_lines(owner)
                except Exception:
                    logger.exception("定制分镜后台受理失败，将从已提交进度恢复", extra={"user_id": owner})
        except Exception:
            logger.exception("定制分镜受理队列读取失败")
        await asyncio.sleep(3)
