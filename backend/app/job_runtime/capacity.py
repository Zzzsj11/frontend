from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import GenerationJobModel


def video_occupied():

    terminal = GenerationJobModel.request["_providerTerminalResponse"]["status"].as_string()
    return func.coalesce(func.upper(terminal), "").not_in(("SUCCEEDED", "FAILED", "CANCELLED")) & or_(
        (GenerationJobModel.status == "running") & (GenerationJobModel.phase != "storing_media"),
        GenerationJobModel.phase.in_(("manual_review", "auto_reconciling")),
        (GenerationJobModel.status == "failed") & GenerationJobModel.provider_task_id.is_not(None) & GenerationJobModel.error.contains("核查原任务"),
        (GenerationJobModel.status == "queued") & (GenerationJobModel.provider_task_id.is_not(None) | GenerationJobModel.idempotency_key.is_not(None)),
    )


async def video_capacity(db, job_id, pool, limit):
    from ..worker_queues import VIDEO_POOLS, pool_column

    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("mv:video:capacity", 0))))
    base = select(func.count()).select_from(GenerationJobModel).where(GenerationJobModel.kind == "video", GenerationJobModel.id != job_id, video_occupied())
    if await db.scalar(base) >= settings.video_total_slots:
        return False
    quota = settings.video_model_slots if pool in VIDEO_POOLS.values() else limit
    return not pool or await db.scalar(base.where(pool_column() == pool)) < quota


async def durable_pool_available(db: AsyncSession, pool: str, limit: int, job_id: str) -> bool:
    """Serialize capacity check and the queued→running transition in the same PostgreSQL transaction."""
    locked = await db.scalar(select(func.pg_try_advisory_xact_lock(func.hashtextextended("mv:execution:" + pool, 0))))
    if not locked:
        return False
    occupied = await db.scalar(
        select(func.count())
        .select_from(GenerationJobModel)
        .where(
            GenerationJobModel.status == "running",
            GenerationJobModel.id != job_id,
            GenerationJobModel.request["_executionPool"].as_string() == pool,
        )
    )
    return occupied < max(1, min(1000, limit))
