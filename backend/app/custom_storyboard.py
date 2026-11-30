"""Durable prompt admission for multi-group custom storyboards."""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .agent_attribution import attribution_context
from .database import session_factory
from .generation_preferences import snapshot_text_selection
from .jobs import Job, jobs
from .models import DigitalHumanModel, GenerationJobModel, ProjectModel, ProjectTaskModel, StoryboardLineModel, UserModel, utcnow
from .usage_quota import consume_daily_quota

logger = logging.getLogger(__name__)
PROMPT_ADMISSION_LIMIT = 100


async def reserve_custom_batch_quota(db: AsyncSession, user: UserModel, groups: int, shots: int) -> dict:
    """Accept the initial outlines and their exact number of prompts in the creation transaction."""
    outline = await snapshot_text_selection(db, user.id, "general_outline")
    line = outline if (user.generation_preferences or {}).get("text") else await snapshot_text_selection(db, user.id, "storyboard_line")
    await consume_daily_quota(db, user_id=user.id, category="chat", count=groups * (1 + shots), commit=False)
    return {"outline": outline, "line": line}


async def enqueue_custom_outline(db: AsyncSession, task: ProjectTaskModel, user: UserModel, humans: list[DigitalHumanModel], line_ids: list[str], text_models: dict) -> Job:
    from .domain import _identity_only_human

    job = await jobs.enqueue(
        db,
        "general_outline",
        {
            "_provider": "internal",
            "selected_humans": [_identity_only_human(human) for human in humans],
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
    from .domain import _enqueue_storyboard_line, _running_line_count, run_storyboard_job

    row = GenerationJobModel
    admitted = []
    async with session_factory.begin() as db:
        user = await db.scalar(select(UserModel).where(UserModel.id == user_id, UserModel.deleted_at.is_(None), UserModel.status == "active").with_for_update())
        if user is None:
            return 0
        parent = await db.scalar(pending_outlines().where(row.user_id == user_id, row.status == "succeeded").order_by(row.created_at, row.id).limit(1).with_for_update())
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
                    .order_by(StoryboardLineModel.sort_order)
                )
            )
            targets = [line for line in lines if line.id in remaining and line.generation_status == "pending"]
            remaining = {line.id for line in targets[available:]}
            with attribution_context(parent.generation_origin, parent.agent_name, parent.agent_run_id, parent.test_run_id):
                for line in targets[:available]:
                    job = await _enqueue_storyboard_line(db, task, line, lines, False, user, prepaid_selection=request["initialLineModel"])
                    admitted.append(job)
        parent.request = {**request, "initialLineIds": sorted(remaining), "initialLinesPending": bool(remaining)}
    for index, job in enumerate(admitted):
        await jobs.dispatch(job, run_storyboard_job, wake=index == 0)
    return len(admitted)


async def serve() -> None:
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
