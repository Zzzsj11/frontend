from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from .agent_attribution import attribution_context, current_agent_attribution, current_test_run_id
from .config import settings
from .database import session_factory
from .error_logging import redact_error_text
from .job_runtime import delivery, persistence, provider_records, recovery, state
from .job_runtime.capacity import durable_pool_available, video_capacity, video_occupied
from .job_runtime.delivery import record_media_usage
from .job_runtime.recovery import RECOVERY_WINDOW_SECONDS, VIDEO_JOB_TIMEOUT_SECONDS
from .job_runtime.state import (
    Job,
    JobExpiredError,
    JobRunner,
    automatic_reconciliation,
    needs_provider_reconciliation,
    public_phase,
    unverified_video_failure,
    video_query_identity,
)
from .models import GenerationJobModel
from .redis_store import ExecutionStoreUnavailable, acquire_execution_lease, cache_job, notify_worker, release_execution_lease, renew_execution_lease
from .token_usage import add_token_usage

logger = logging.getLogger(__name__)


class JobManager:
    def __init__(self, execution_slots: dict[str, asyncio.Semaphore] | None = None) -> None:
        # 本进程内活跃协程的 job id：对账/恢复时防止重复挂轮询
        self._active: set[str] = set()
        # 受理上限与实际供应商调用并发分离：超出槽位的任务保持 queued。
        self._execution_slots = execution_slots or {}
        # 模型注册中心可为每个模型声明独立执行池和并发上限。任务创建时把能力
        # 快照写进 request，保证模型配置后续变化不会改变已排队任务的调度语义。
        self._model_execution_slots: dict[str, tuple[int, asyncio.Semaphore]] = {}

    def _execution_slot(self, job: Job) -> asyncio.Semaphore | None:
        request = job.request or {}
        pool = str(request.get("_executionPool") or "").strip()
        raw_limit = request.get("_executionConcurrency")
        if job.kind == "video" and settings.database_url.startswith("postgresql"):
            from .worker_queues import VIDEO_POOLS, pool_name

            pool = pool_name(request) or "video:legacy"
            raw_limit = settings.video_model_slots if pool in VIDEO_POOLS.values() else (raw_limit or settings.video_total_slots)
        if pool and raw_limit is not None:
            limit = max(1, min(1000, int(raw_limit)))
            configured = self._model_execution_slots.get(pool)
            if configured is None:
                configured = (limit, asyncio.Semaphore(limit))
                self._model_execution_slots[pool] = configured
            return configured[1]
        return self._execution_slots.get(job.kind)

    async def create(
        self,
        kind: str,
        request: dict[str, Any],
        runner: JobRunner,
        *,
        user_id: str,
        project_id: str | None = None,
        project_task_id: str | None = None,
        storyboard_line_id: str | None = None,
    ) -> Job:
        async with session_factory() as session:
            job = await self.enqueue(
                session,
                kind,
                request,
                user_id=user_id,
                project_id=project_id,
                project_task_id=project_task_id,
                storyboard_line_id=storyboard_line_id,
            )
            await session.commit()
        await self.dispatch(job, runner)
        return job

    async def enqueue(
        self,
        session: AsyncSession,
        kind: str,
        request: dict[str, Any],
        *,
        user_id: str,
        project_id: str | None = None,
        project_task_id: str | None = None,
        storyboard_line_id: str | None = None,
        text_model_selection: dict | None = None,
        enqueued_at: datetime | None = None,
        flush: bool = True,
    ) -> Job:
        """Add a replayable job to the caller's transaction without dispatching it."""
        if kind in {"chat", "ass_outline", "general_outline", "ass_segment_retry", "storyboard_line", "prompt_optimization"}:
            from .generation_preferences import snapshot_text_selection

            request = {**request, "_textSelection": text_model_selection or await snapshot_text_selection(session, user_id, kind)}
        now = enqueued_at.timestamp() if enqueued_at else time.time()
        generation_origin, agent_name, agent_run_id = current_agent_attribution()
        job = Job(
            id=f"job-{uuid.uuid4().hex}",
            kind=kind,
            created_at=now,
            updated_at=now,
            user_id=user_id,
            project_id=project_id,
            project_task_id=project_task_id,
            storyboard_line_id=storyboard_line_id,
            request=request,
        )
        session.add(
            GenerationJobModel(
                id=job.id,
                created_at=enqueued_at or datetime.fromtimestamp(now, timezone.utc),
                kind=kind,
                request=request,
                user_id=user_id,
                project_id=project_id,
                project_task_id=project_task_id,
                storyboard_line_id=storyboard_line_id,
                generation_origin=generation_origin,
                agent_name=agent_name,
                agent_run_id=agent_run_id,
                test_run_id=current_test_run_id(),
            )
        )
        if flush:
            await session.flush()
        return job

    async def dispatch(self, job: Job, runner: JobRunner, *, wake: bool = True) -> None:
        """Dispatch only after the transaction that created the job has committed."""
        await cache_job(job.id, job.cache_snapshot())
        if settings.job_execution_mode == "worker":
            from .worker_queues import queue_for

            if wake:
                await notify_worker(queue_for(job.kind, job.request))
        else:
            asyncio.create_task(self._run(job, runner))

    async def run_claimed(self, job: Job, runner: JobRunner) -> None:
        """Execute a job atomically claimed by an external worker."""
        async with session_factory() as session:
            row = await session.get(GenerationJobModel, job.id)
            attribution = (row.generation_origin, row.agent_name, row.agent_run_id, row.test_run_id) if row else ("business", "", "", "")
        with attribution_context(*attribution):
            await self._run(job, runner)

    async def _persist(self, job: Job, *, provider_confirmed_recovery: bool = False) -> None:
        return await persistence.persist_status(job, provider_confirmed_recovery=provider_confirmed_recovery)

    async def update_progress(self, job: Job, progress: int) -> None:
        return await persistence.update_progress(job, progress)

    async def heartbeat(self, job: Job) -> None:
        """Refresh a running job lease without changing its visible progress."""
        await self.update_progress(job, job.progress)

    async def _run(self, job: Job, runner: JobRunner) -> None:
        self._active.add(job.id)
        slots = self._execution_slot(job)
        distributed_lease: tuple[str, str] | None = None
        lease_heartbeat: asyncio.Task | None = None
        try:
            if job.database_pool_reserved:
                await self._execute(job, runner)
            elif job.execution_lease:
                distributed_lease = job.execution_lease
                lease_heartbeat = self._lease_heartbeat(*distributed_lease)
                await self._execute(job, runner)
            elif slots:
                async with slots:
                    distributed_lease, lease_heartbeat = await self._acquire_distributed_slot(job)
                    await self._execute(job, runner)
            else:
                await self._execute(job, runner)
        except ExecutionStoreUnavailable as exc:
            job.status, job.phase, job.error = "failed", "failed", str(exc)
        except asyncio.CancelledError:
            if job.kind in {"image", "video"} and (job.provider_task_id or job.phase == "submitting_provider"):
                media_name = "图片" if job.kind == "image" else "视频"
                job.status, job.phase, job.error = "failed", "manual_review", f"{media_name}执行中断，请核查原任务"
            else:
                job.status, job.phase = "cancelled", "cancelled"
            raise
        finally:
            if lease_heartbeat:
                lease_heartbeat.cancel()
                await asyncio.gather(lease_heartbeat, return_exceptions=True)
            if distributed_lease:
                await release_execution_lease(*distributed_lease)
            self._active.discard(job.id)
            await self._persist(job)
            if job.kind == "video" and job.status in {"succeeded", "failed", "cancelled"}:
                from .video_billing import reconcile_video_billing

                try:
                    async with session_factory() as session:
                        await reconcile_video_billing(session, [job.id])
                        await session.commit()
                except Exception:
                    # 对账可由后台幂等补算，不能反过来改变已经落库的视频终态。
                    logger.exception("video billing reconciliation failed: job_id=%s", job.id)

    async def _acquire_distributed_slot(self, job: Job) -> tuple[tuple[str, str] | None, asyncio.Task | None]:
        request = job.request or {}
        pool = str(request.get("_executionPool") or "").strip()
        raw_limit = request.get("_executionConcurrency")
        if job.kind == "video" and settings.database_url.startswith("postgresql"):
            from .worker_queues import pool_name

            pool = pool_name(request)
            raw_limit = raw_limit or settings.video_total_slots
        elif not pool or raw_limit is None:
            return None, None
        limit = max(1, min(1000, int(raw_limit)))
        ttl = max(60, settings.worker_stale_seconds)
        deadline = time.monotonic() + ttl
        while True:
            if settings.database_url.startswith("postgresql"):
                async with session_factory() as db:
                    capacity = video_capacity(db, job.id, pool, limit) if job.kind == "video" else durable_pool_available(db, pool, limit, job.id)
                    if await capacity:
                        row = await db.get(GenerationJobModel, job.id, with_for_update=True)
                        if job.worker_id and (not row or row.worker_id != job.worker_id):
                            raise JobExpiredError("工单执行权已转移")
                        if not row or row.status not in {"queued", "running"}:
                            raise JobExpiredError("工单已终止")
                        row.status, row.phase = "running", "claimed"
                        await db.commit()
                        job.database_pool_reserved = True
                        return None, None
                token = None
            else:
                try:
                    token = await acquire_execution_lease(pool, limit, ttl)
                except ExecutionStoreUnavailable:
                    if time.monotonic() >= deadline:
                        raise
                    await asyncio.sleep(min(1.0, settings.worker_poll_seconds))
                    continue
                deadline = time.monotonic() + ttl
            if token:
                break
            await asyncio.sleep(min(1.0, settings.worker_poll_seconds))

        job.execution_lease = (pool, token)
        return (pool, token), self._lease_heartbeat(pool, token)

    def _lease_heartbeat(self, pool: str, token: str) -> asyncio.Task:
        ttl = max(60, settings.worker_stale_seconds)

        async def heartbeat() -> None:
            while True:
                await asyncio.sleep(max(5.0, ttl / 3))
                try:
                    if not await renew_execution_lease(pool, token, ttl):
                        logger.warning("模型池租约已丢失 pool=%s", pool)
                        return
                except ExecutionStoreUnavailable:
                    logger.warning("模型池续租暂不可用 pool=%s", pool)

        return asyncio.create_task(heartbeat())

    async def _execute(self, job: Job, runner: JobRunner) -> None:
        """拿到执行槽位后才进入 running，供应商调用完成前一直占用槽位。"""
        job.status, job.progress, job.phase = "running", 5, "executing"
        await self._persist(job)
        if job.worker_id:
            await self.heartbeat(job)
        try:
            from .generation_context import run_with_context

            job.result = await run_with_context(job, runner)
            job.progress, job.status, job.phase = 100, "succeeded", "succeeded"
            await self._persist_asset(job)
        except JobExpiredError:
            pass
        except Exception as exc:
            uncertain_submission = bool(getattr(exc, "requires_reconciliation", False)) or (
                job.phase == "submitting_provider" and not bool(getattr(exc, "submission_certain", False))
            )
            job.status = "failed"
            job.phase = "manual_review" if uncertain_submission else "failed"
            if getattr(exc, "requires_reconciliation", False):
                prefix = "平台已受理，结果或计费状态待核对，请勿重复生成；"
            elif uncertain_submission and job.idempotency_key:
                prefix = "供应商创建接口未返回可确认结果，请先人工核对供应商任务；"
            elif uncertain_submission:
                prefix = "供应商创建结果不确定且不支持幂等重提，请先人工核对供应商任务；"
            else:
                prefix = ""
            job.error = redact_error_text(f"{prefix}{exc}")
            if not getattr(exc, "usage_recorded", False):
                async with session_factory() as session:
                    owner = await session.get(GenerationJobModel, job.id, with_for_update=True)
                    if job.worker_id and (not owner or owner.worker_id != job.worker_id):
                        logger.warning("Ignoring stale worker failure persistence: job_id=%s", job.id)
                        return
                    operation = f"generation_{job.kind}_failed"
                    provider = str(getattr(exc, "provider", ""))
                    model_name = str(getattr(exc, "model", "") or (job.request or {}).get("model") or "")
                    usage, request_id = getattr(exc, "usage", {}), getattr(exc, "request_id", None)
                    if owner and job.kind in {"image", "video"} and request_id:
                        if job.kind == "image" and getattr(exc, "requires_reconciliation", False) and usage:
                            # The original image call has usage even if local delivery failed.
                            operation = "generation_image"
                            job.result = {**(job.result or {}), "usage": usage}
                        await record_media_usage(session, owner, usage, request_id, operation, provider, model_name)
                    else:
                        add_token_usage(
                            session,
                            operation=operation,
                            provider=provider,
                            model=model_name,
                            usage=usage,
                            user_id=job.user_id,
                            project_id=job.project_id,
                            project_task_id=job.project_task_id,
                            storyboard_line_id=job.storyboard_line_id,
                            generation_job_id=job.id,
                            request_id=request_id,
                        )
                    await session.commit()

    async def _persist_asset(self, job: Job, *, provider_confirmed_recovery: bool = False) -> None:
        return await delivery.deliver_result(job, provider_confirmed_recovery=provider_confirmed_recovery)

    async def expire_overdue_video_jobs(self) -> int:
        return await recovery.expire_overdue_video_jobs()

    async def record_provider_request(self, job: Job, payload: dict[str, Any]) -> None:
        return await provider_records.record_provider_request(job, payload)

    async def record_provider_response(self, job: Job, stage: str, payload: dict[str, Any]) -> None:
        return await provider_records.record_provider_response(job, stage, payload)

    async def set_provider_task(self, job: Job, provider: str, task_id: str, *, idempotency_key: str | None = None) -> None:
        return await provider_records.set_provider_task(job, provider, task_id, idempotency_key=idempotency_key)

    def is_active(self, job_id: str) -> bool:
        return job_id in self._active

    def _from_model(self, model: GenerationJobModel) -> Job:
        return state.job_from_row(model)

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
        return await provider_records.record_provider_attempt(job, stage=stage, outcome=outcome, detail=detail, provider_task_id=provider_task_id, increment=increment)

    async def mark_provider_submitting(self, job: Job) -> None:
        return await provider_records.mark_provider_submitting(job)

    async def recover_stale_jobs(self, runner: JobRunner) -> dict[str, int]:
        """重启后恢复媒体生成任务：内存协程已丢，有供应商 taskId 且未过期的续跑轮询挽回结果，其余判败"""
        to_resume, stale_failed, queued_video_ids = await recovery.collect_stale_jobs()
        for job in to_resume:
            asyncio.create_task(self._run(job, runner))
        if queued_video_ids:
            from .storyboard_batch import dispatch_inline_videos

            await dispatch_inline_videos(queued_video_ids)
        return {"resumed": len(to_resume) + len(queued_video_ids), "failed": len(stale_failed)}

    async def resume_one(self, job_id: str, runner: JobRunner) -> Job | None:
        """对账发现供应商仍在执行而本机无活跃协程时，重新挂起轮询（不重复提交任务）"""
        if job_id in self._active:
            return None
        async with session_factory() as session:
            model = await session.get(GenerationJobModel, job_id)
            if not model or model.deleted_at is not None or model.status not in {"queued", "running"} or not model.provider_task_id:
                return None
            job = self._from_model(model)
        await cache_job(job.id, job.cache_snapshot())
        asyncio.create_task(self._run(job, runner))
        return job

    async def finalize_success(self, job: Job, result: dict[str, Any]) -> Job:
        """对账确认供应商已成功：补写资产与终态"""
        if job.status != "succeeded":
            job.result = result
            job.progress, job.status, job.phase, job.error = 100, "succeeded", "succeeded", None
            await self._persist_asset(job, provider_confirmed_recovery=True)
            await cache_job(job.id, job.cache_snapshot())
        return job

    async def finalize_failure(self, job: Job, error: str) -> Job:
        if job.status != "failed":
            job.status, job.error = "failed", redact_error_text(error)
            await self._persist(job)
        return job

    async def get(self, job_id: str, user_id: str | None = None) -> Job | None:
        async with session_factory() as session:
            model = await session.get(GenerationJobModel, job_id)
            if not model or model.deleted_at is not None or (user_id is not None and model.user_id != user_id):
                return None
            job = self._from_model(model)
        return job


_provider_generation_slots = asyncio.Semaphore(settings.provider_generation_worker_concurrency)


jobs = JobManager({"image": _provider_generation_slots, "video": _provider_generation_slots})


__all__ = [
    "Job",
    "JobRunner",
    "JobExpiredError",
    "unverified_video_failure",
    "needs_provider_reconciliation",
    "automatic_reconciliation",
    "video_query_identity",
    "public_phase",
    "video_occupied",
    "video_capacity",
    "durable_pool_available",
    "record_media_usage",
    "JobManager",
    "jobs",
    "RECOVERY_WINDOW_SECONDS",
    "VIDEO_JOB_TIMEOUT_SECONDS",
]
