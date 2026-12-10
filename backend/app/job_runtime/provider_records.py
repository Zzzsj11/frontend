from __future__ import annotations

import time
from typing import Any

from app.job_runtime.state import Job, JobExpiredError, _timestamp

from ..config import settings
from ..database import session_factory
from ..error_logging import _redact, redact_error_text
from ..models import GenerationJobModel, utcnow
from ..redis_store import ExecutionStoreUnavailable, cache_job, renew_execution_lease


async def record_provider_request(job: Job, payload: dict[str, Any]) -> None:
    """Save the wire payload (never authentication headers) for contract diagnosis."""
    job.request = {**(job.request or {}), "_providerRequest": _redact(payload)}
    async with session_factory() as session:
        model = await session.get(GenerationJobModel, job.id)
        if model and (not job.worker_id or model.worker_id == job.worker_id):
            model.request = job.request
            await session.commit()


async def record_provider_response(job: Job, stage: str, payload: dict[str, Any]) -> None:
    """Keep the upstream response with the durable job, including failed tasks."""
    if stage not in {"submission", "terminal", "rejected_before_acceptance"}:
        raise ValueError("invalid provider response stage")
    key = "_providerTerminalResponse" if stage == "terminal" else "_providerSubmissionResponse"
    job.request = {**(job.request or {}), key: _redact(payload)}
    if stage == "terminal" and job.kind == "video" and job.provider == "all-in-one":
        from ..all_in_one import confirmed_generation_failure

        if confirmed_generation_failure(job.provider_task_id, payload):
            job.request["_verifiedFailureTaskId"] = job.provider_task_id
    async with session_factory() as session:
        model = await session.get(GenerationJobModel, job.id)
        if model and (not job.worker_id or model.worker_id == job.worker_id):
            model.request = job.request
            await session.commit()


async def set_provider_task(job: Job, provider: str, task_id: str, *, idempotency_key: str | None = None) -> None:
    """供应商 taskId 即时落库：重启恢复与后台对账都依赖它，成功失败都要保留"""
    job.provider, job.provider_task_id, job.phase = provider, task_id, "provider_running"
    if idempotency_key:
        job.idempotency_key = idempotency_key
    job.updated_at = time.time()
    job.provider_submitted_at = job.provider_submitted_at or job.updated_at
    async with session_factory() as session:
        model = await session.get(GenerationJobModel, job.id, with_for_update=True)
        if job.worker_id and (not model or model.worker_id != job.worker_id):
            raise JobExpiredError("工单已被其他 Worker 接管，停止写入供应商任务")
        if model:
            model.provider, model.provider_task_id = job.provider, job.provider_task_id
            model.idempotency_key = job.idempotency_key
            model.phase = job.phase
            model.provider_submitted_at = model.provider_submitted_at or utcnow()
            job.provider_submitted_at = _timestamp(model.provider_submitted_at)
            await session.commit()
    await cache_job(job.id, job.cache_snapshot())


async def record_provider_attempt(
    self,
    job: Job,
    *,
    stage: str,
    outcome: str,
    detail: str = "",
    provider_task_id: str | None = None,
    increment: bool = False,
) -> None:
    """Persist a bounded supplier-attempt audit trail without exposing credentials."""
    if increment:
        job.attempt += 1
    request = dict(job.request or {})
    attempts = list(request.get("_providerAttempts") or [])[-9:]
    attempts.append(
        {
            "attempt": job.attempt,
            "stage": stage,
            "outcome": outcome,
            "detail": redact_error_text(detail)[:500],
            "providerTaskId": provider_task_id,
            "recordedAt": utcnow().isoformat(),
        }
    )
    request["_providerAttempts"] = attempts
    job.request = request
    async with session_factory() as session:
        model = await session.get(GenerationJobModel, job.id)
        if model and (not job.worker_id or model.worker_id == job.worker_id):
            model.attempt = job.attempt
            model.request = request
            await session.commit()
    await cache_job(job.id, job.cache_snapshot())


async def mark_provider_submitting(job: Job) -> None:
    """标记供应商创建窗口，并在发请求前持久化已确定的幂等键。"""
    if job.execution_lease and not await renew_execution_lease(*job.execution_lease, max(60, settings.worker_stale_seconds)):
        raise ExecutionStoreUnavailable("模型执行槽已失效，请重试")
    async with session_factory() as session:
        model = await session.get(GenerationJobModel, job.id, with_for_update=True)
        if job.worker_id and (not model or model.worker_id != job.worker_id):
            raise JobExpiredError("工单执行权已转移")
        if model and model.status in {"failed", "cancelled", "succeeded"}:
            job.status, job.phase, job.error = model.status, model.phase, model.error
            raise JobExpiredError("工单已结束")
        if model and model.deleted_at:
            job.status, job.phase, job.error = "cancelled", "cancelled", "工单已删除"
            raise JobExpiredError(job.error)
        job.phase = "submitting_provider"
        if model:
            model.phase = job.phase
            if job.idempotency_key:
                model.idempotency_key = job.idempotency_key
            await session.commit()
    await cache_job(job.id, job.cache_snapshot())
