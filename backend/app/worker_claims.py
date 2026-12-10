from __future__ import annotations

from datetime import timedelta

from sqlalchemy import Integer, func, or_, select

from app.media_providers.errors import ProviderError
from app.media_providers.protocols import validate_media_job_source

from .config import settings
from .database import session_factory
from .jobs import Job, durable_pool_available, jobs
from .models import GenerationJobModel, utcnow
from .redis_store import ExecutionStoreUnavailable, acquire_execution_lease, release_execution_lease


def _claim_priority(model: GenerationJobModel, active_by_task: dict[str, int]) -> tuple[int, object]:
    return active_by_task.get(model.project_task_id, 0), model.created_at


def _job_from_model(model: GenerationJobModel) -> Job:
    return jobs._from_model(model)


def _reject_unsupported_media_job(model: GenerationJobModel) -> bool:
    if model.kind not in {"image", "video"}:
        return False
    try:
        validate_media_job_source(model)
    except ProviderError as exc:
        model.status, model.phase = "failed", "manual_review"
        model.error = str(exc)
        model.finished_at = utcnow()
        model.worker_id = model.heartbeat_at = model.lease_expires_at = None
        return True
    return False


async def _claim(kinds: tuple[str, ...], providers: tuple[str, ...], worker_id: str = "test-worker", queue: str = "") -> Job | None:
    claimed = await _claim_batch(kinds, providers, worker_id, queue, 1)
    return next(iter(claimed), None)


async def _claim_batch(kinds, providers, worker_id, queue, free):
    from .jobs import video_occupied
    from .worker_queues import VIDEO_POOLS, pool_column, pool_name, queue_conditions

    row = GenerationJobModel
    scope = queue_conditions(kinds, providers, queue)
    eligible = [*scope, row.status == "queued", or_(row.deleted_at.is_(None), row.kind.in_(("image", "video")) & row.provider_task_id.is_not(None))]
    batch = []
    async with session_factory() as session:
        pg = session.get_bind().dialect.name == "postgresql"
        occupied = {}
        if "video" in kinds and pg:
            await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("mv:video:capacity", 0))))
            pool = pool_column()
            occupied = dict((await session.execute(select(pool, func.count()).where(row.kind == "video", video_occupied()).group_by(pool))).all())
            if queue == "video:other" and len(
                set(await session.scalars(select(pool).where(row.kind == "video", row.status == "queued", row.deleted_at.is_(None), pool.in_(VIDEO_POOLS.values())).distinct()))
            ) == len(VIDEO_POOLS):
                eligible.append(row.provider_task_id.is_not(None) | row.idempotency_key.is_not(None))
            # Recover already admitted work even when no fresh capacity remains.
            resumed = row.provider_task_id.is_not(None) | row.idempotency_key.is_not(None)
            if sum(occupied.values()) >= settings.video_total_slots:
                eligible.append((row.kind != "video") | resumed)
            full = [pool for pool in VIDEO_POOLS.values() if occupied.get(pool, 0) >= settings.video_model_slots]
            if full:
                eligible.append((row.kind != "video") | resumed | pool_column().not_in(full))
        if pg and ("export" in kinds or "mv_export" in kinds):
            await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("mv:export:render", 0))))
        zip_slots = settings.export_concurrency
        if "export" in kinds:
            exports = [row.kind == "export", row.deleted_at.is_(None)]
            running = row.status == "running"
            zip_slots -= await session.scalar(select(func.count()).select_from(row).where(*exports, running))
            if zip_slots <= 0:
                eligible.append(row.kind != "export")
            else:
                # Keep filling the active project's slots and drain its final wave before switching.
                leader = (
                    await session.execute(
                        select(row.project_id).where(*exports, *scope, row.status.in_(("running", "queued"))).order_by(running.desc(), row.created_at, row.id).limit(1)
                    )
                ).first()
                if leader:
                    eligible.append((row.kind != "export") | row.project_id.is_not_distinct_from(leader.project_id))
        if "mv_export" in kinds:
            if await session.scalar(select(row.id).where(row.kind == "mv_export", row.status == "running", row.deleted_at.is_(None)).limit(1)):
                eligible.append(row.kind != "mv_export")
        if pg:
            pool_counts = occupied
            if not queue and any(kind != "video" for kind in kinds):
                # A 1000-row page from a saturated pool must not hide a different model behind it.
                pool = pool_column()
                pool_counts = dict(
                    (await session.execute(select(pool, func.count()).where(row.status == "running", row.request["_executionPool"].as_string().is_not(None)).group_by(pool))).all()
                )
            for name, used in pool_counts.items():
                if name and name not in VIDEO_POOLS.values():
                    eligible.append(
                        (pool_column() != name)
                        | row.provider_task_id.is_not(None)
                        | row.idempotency_key.is_not(None)
                        | (func.coalesce(row.request["_executionConcurrency"].as_integer(), 1000).cast(Integer) > used)
                    )
        # Only lightweight identifiers enter the 1000-row candidate window.
        candidates = (
            await session.execute(
                select(row.id, row.kind, row.project_task_id, row.created_at, pool_column().label("pool")).where(*eligible).order_by(row.created_at, row.id).limit(1000)
            )
        ).all()
        tasks = {item.project_task_id for item in candidates if item.project_task_id}
        active = {}
        if tasks:
            active = dict(
                (
                    await session.execute(
                        select(row.project_task_id, func.count())
                        .where(*scope, row.status == "running", row.deleted_at.is_(None), row.project_task_id.in_(tasks))
                        .group_by(row.project_task_id)
                    )
                ).all()
            )
        unavailable = set()
        rendered = False
        leases = []
        try:
            while candidates and len(batch) < min(32, free):
                candidate = min(candidates, key=lambda c: _claim_priority(c, active))
                candidates.remove(candidate)
                if candidate.pool in unavailable:
                    candidates = [c for c in candidates if c.pool != candidate.pool]
                    continue
                model = await session.scalar(select(row).where(row.id == candidate.id, *eligible).with_for_update(skip_locked=True))
                if not model or _reject_unsupported_media_job(model) or (rendered and model.kind == "mv_export"):
                    continue
                pool = pool_name(model.request or {})
                limit = (model.request or {}).get("_executionConcurrency")
                lease = None
                if pg and model.kind == "video":
                    if not (model.provider_task_id or model.idempotency_key):
                        cap = settings.video_model_slots if pool in VIDEO_POOLS.values() else limit
                        if sum(occupied.values()) >= settings.video_total_slots:
                            break
                        if cap and occupied.get(pool, 0) >= int(cap):
                            unavailable.add(pool)
                            continue
                        occupied[pool] = occupied.get(pool, 0) + 1
                elif pool and limit is not None:
                    if pg:
                        available = await durable_pool_available(session, pool, int(limit), model.id)
                    else:
                        try:
                            token = await acquire_execution_lease(pool, max(1, min(1000, int(limit))), max(60, settings.worker_stale_seconds))
                        except ExecutionStoreUnavailable:
                            token = None
                        available = bool(token)
                        if token:
                            lease = (pool, token)
                            leases.append(lease)
                    if not available:
                        unavailable.add(pool)
                        continue
                now = utcnow()
                model.status, model.phase, model.worker_id = "running", "claimed", worker_id
                model.claimed_at = model.heartbeat_at = now
                model.lease_expires_at = now + timedelta(seconds=settings.worker_stale_seconds)
                job = _job_from_model(model)
                job.database_pool_reserved, job.execution_lease = pg, lease
                batch.append(job)
                active[model.project_task_id] = active.get(model.project_task_id, 0) + 1
                rendered |= model.kind == "mv_export"
                if model.kind == "export":
                    zip_slots -= 1
                    if zip_slots == 0:
                        candidates = [c for c in candidates if c.kind != "export"]
            await session.commit()
        except BaseException:
            for lease in leases:
                await release_execution_lease(*lease)
            raise
    return batch
