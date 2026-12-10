from __future__ import annotations

import time
from datetime import timedelta

from app.job_runtime.state import Job, JobExpiredError, _timestamp

from ..config import settings
from ..database import session_factory
from ..models import GenerationJobModel, utcnow
from ..redis_store import cache_job


async def persist_status(job: Job, *, provider_confirmed_recovery: bool = False) -> None:
    job.updated_at = time.time()
    async with session_factory() as session:
        model = await session.get(GenerationJobModel, job.id, with_for_update=True)
        if model:
            if model.worker_id and model.worker_id.startswith("reconcile-") and model.worker_id != job.worker_id:
                return
            if model.status == "succeeded" and job.status != "succeeded":
                return
            # The deadline reaper may fail a task while this worker is
            # awaiting the provider. Never let stale in-memory state revive it.
            if not provider_confirmed_recovery and model.status in {"failed", "cancelled"} and job.status not in {"failed", "cancelled"}:
                job.status, job.phase = model.status, model.phase
                job.error = model.error
                await cache_job(job.id, job.cache_snapshot())
                return
            if job.worker_id and model.worker_id != job.worker_id:
                return
            if model.kind == "export" and model.phase == "cancelling":
                if job.status not in {"cancelled", "failed", "succeeded"}:
                    return
                job.status, job.phase, job.error = "cancelled", "cancelled", None
            model.status, model.progress, model.result, model.error = job.status, job.progress, job.result, job.error
            model.provider, model.provider_task_id = job.provider, job.provider_task_id
            model.phase = job.phase
            model.attempt = job.attempt
            if job.idempotency_key:
                model.idempotency_key = job.idempotency_key
            if job.status == "running" and job.phase != "claimed":
                model.started_at = model.started_at or utcnow()
                job.started_at = _timestamp(model.started_at)
            if job.status in {"succeeded", "failed", "cancelled"}:
                model.finished_at = utcnow()
            from ..export_state import sync_export_failure

            await sync_export_failure(session, model)
            await session.commit()
            job.updated_at = model.updated_at.timestamp()
    await cache_job(job.id, job.cache_snapshot())


async def update_progress(job: Job, progress: int) -> None:
    # Progress doubles as the durable worker heartbeat. PostgreSQL remains
    # authoritative when Redis or the worker process disappears.
    job.progress = max(job.progress, min(progress, 99))
    job.updated_at = time.time()
    async with session_factory() as session:
        model = await session.get(GenerationJobModel, job.id, with_for_update=True)
        if job.worker_id and (not model or model.worker_id != job.worker_id):
            raise JobExpiredError("工单已被其他 Worker 接管")
        if model and model.status in {"failed", "cancelled"}:
            job.status, job.phase = model.status, model.phase
            job.error = model.error
            await cache_job(job.id, job.cache_snapshot())
            raise JobExpiredError(job.error or "生成任务已结束")
        if model and model.status == "running" and (not job.worker_id or model.worker_id == job.worker_id):
            model.progress = job.progress
            model.phase = job.phase
            now = utcnow()
            model.heartbeat_at = now
            model.lease_expires_at = now + timedelta(seconds=settings.worker_stale_seconds)
            await session.commit()
    await cache_job(job.id, job.cache_snapshot())
