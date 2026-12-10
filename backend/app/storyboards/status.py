from __future__ import annotations

import asyncio

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import session_factory
from app.models import ProjectTaskModel, StoryboardLineModel

storyboard_generation_slots = asyncio.Semaphore(settings.storyboard_generation_concurrency)


STORYBOARD_STATUS_RETRY_LIMIT = 3


def _is_deadlock_error(exc: BaseException) -> bool:
    """PostgreSQL deadlock SQLSTATE is stable even when wrapped by SQLAlchemy/asyncpg."""
    current: BaseException | None = exc
    while current is not None:
        if getattr(current, "sqlstate", None) == "40P01" or getattr(current, "pgcode", None) == "40P01":
            return True
        current = getattr(current, "orig", None) or current.__cause__
    return "DeadlockDetectedError" in type(exc).__name__ or "deadlock detected" in str(exc).lower()


_pending_status_refreshes: dict[tuple[asyncio.AbstractEventLoop, str], asyncio.Task] = {}


async def _refresh_storyboard_status_for_task(task_id: str) -> None:
    # Only coalesce callers whose line transactions committed before this read.
    key = (asyncio.get_running_loop(), task_id)
    task = _pending_status_refreshes.get(key)
    if task is None:

        async def refresh():
            try:
                await asyncio.sleep(0.025)
            finally:
                _pending_status_refreshes.pop(key, None)
            await _read_storyboard_status_for_task(task_id)

        task = _pending_status_refreshes[key] = asyncio.create_task(refresh())
    await asyncio.shield(task)


async def _read_storyboard_status_for_task(task_id: str) -> None:
    """Aggregate project status in a standalone transaction with bounded deadlock retries.

    Keeping this transaction separate is important: prompt persistence inserts usage rows
    whose foreign keys hold KEY SHARE locks on the project task. Trying to upgrade that
    transaction to FOR UPDATE is the lock-order inversion that caused production deadlocks.
    """
    for attempt in range(1, STORYBOARD_STATUS_RETRY_LIMIT + 1):
        try:
            async with session_factory() as session:
                task = (
                    await session.execute(select(ProjectTaskModel).where(ProjectTaskModel.id == task_id, ProjectTaskModel.deleted_at.is_(None)).with_for_update())
                ).scalar_one_or_none()
                if task is None:
                    return
                await _refresh_storyboard_status(session, task, lock_task=False)
                await session.commit()
            return
        except DBAPIError as exc:
            if not _is_deadlock_error(exc) or attempt == STORYBOARD_STATUS_RETRY_LIMIT:
                raise
            await asyncio.sleep(0.05 * (2 ** (attempt - 1)))


async def _refresh_storyboard_status(db: AsyncSession, task: ProjectTaskModel, *, lock_task: bool = True) -> None:
    # 多条提示词可同时完成；仅串行化最终状态汇总，避免旧快照晚提交把 ready 覆盖回 generating。
    if lock_task:
        await db.execute(select(ProjectTaskModel.id).where(ProjectTaskModel.id == task.id).with_for_update())
    statuses = set(
        (await db.execute(select(StoryboardLineModel.generation_status).distinct().where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None))))
        .scalars()
        .all()
    )
    if statuses & {"pending", "running"}:
        task.status = "generating"
    elif statuses == {"succeeded"}:
        task.status = "ready"
    elif {"succeeded", "failed"} <= statuses:
        task.status = "partial"
    elif statuses == {"failed"}:
        task.status = "failed"
    else:
        task.status = "generating"
