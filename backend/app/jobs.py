from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .agent_attribution import attribution_context, current_agent_attribution, current_test_run_id
from .config import settings
from .database import session_factory
from .error_logging import _redact, redact_error_text
from .generation_constraints import ALL_IN_ONE_VIDEO_JOB_TIMEOUT_SECONDS, video_job_timeout_seconds
from .models import GenerationJobModel, ProjectModel, ProjectTaskModel, SceneAssetModel, ShotAssetModel, StoryboardLineModel, TokenUsageModel, utcnow
from .redis_store import ExecutionStoreUnavailable, acquire_execution_lease, cache_job, notify_worker, release_execution_lease, renew_execution_lease
from .token_usage import add_token_usage, normalize_usage

JobRunner = Callable[["Job"], Awaitable[dict[str, Any]]]
logger = logging.getLogger(__name__)


# 重启后可续跑挽回的窗口：供应商任务保留期内、本机协程丢失的僵尸任务重新挂轮询
RECOVERY_WINDOW_SECONDS = 2 * 3600
VIDEO_JOB_TIMEOUT_SECONDS = 20 * 60


class JobExpiredError(RuntimeError):
    """The durable job is no longer eligible to continue execution."""


def _timestamp(value: datetime | float) -> float:
    if isinstance(value, float):
        return value
    # SQLite 读出的 naive 时间按 UTC 解释（生产 PostgreSQL 读出本就走 aware）
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def unverified_video_failure():
    job = GenerationJobModel
    return (
        (job.kind == "video")
        & (job.provider == "all-in-one")
        & (job.status == "failed")
        & job.provider_task_id.is_not(None)
        & (job.provider_task_id != "")
        & ~func.coalesce(job.request["_verifiedFailureTaskId"].as_string() == job.provider_task_id, False)
        & ~func.coalesce(job.request["_adminRetryOverride"]["platformTaskId"].as_string() == job.provider_task_id, False)
    )


def needs_provider_reconciliation(job) -> bool:
    if job.phase in {"manual_review", "auto_reconciling"}:
        return True
    if job.status != "failed" or not job.provider_task_id:
        return False
    if job.kind == "video" and job.provider == "all-in-one":
        from .all_in_one import confirmed_generation_failure

        snapshot = job.request or {}
        if (snapshot.get("_adminRetryOverride") or {}).get("platformTaskId") == job.provider_task_id:
            return False
        return snapshot.get("_verifiedFailureTaskId") != job.provider_task_id and not confirmed_generation_failure(
            job.provider_task_id, snapshot.get("_providerTerminalResponse") or {}
        )
    error = job.error or ""
    return "核查原任务" in error or (job.kind == "image" and ("生成超过10分钟" in error or error.startswith("查询生成状态连续失败")))


def automatic_reconciliation(job) -> bool:
    return (
        job.kind == "video"
        and job.status == "failed"
        and (job.provider or (job.request or {}).get("_provider")) == "all-in-one"
        and bool(job.provider_task_id or job.idempotency_key)
        and needs_provider_reconciliation(job)
    )


def video_query_identity():
    """SQL equivalent of the platform and original request identity checks."""
    job = GenerationJobModel
    provider = func.coalesce(func.nullif(job.provider, ""), job.request["_provider"].as_string())
    return (provider == "all-in-one") & (func.coalesce(func.nullif(job.provider_task_id, ""), func.nullif(job.idempotency_key, "")).is_not(None))


def public_phase(job) -> str:
    if (
        job.status == "failed"
        and job.kind == "video"
        and not job.provider_task_id
        and ((job.request or {}).get("_providerSubmissionResponse") or {}).get("videoCreateOutcome") == "failed"
        and not needs_provider_reconciliation(job)
    ):
        return "video_create_failed"
    return "auto_reconciling" if automatic_reconciliation(job) else "manual_review" if needs_provider_reconciliation(job) else job.phase


@dataclass
class Job:
    id: str
    kind: str
    status: str = "queued"
    progress: int = 0
    result: dict[str, Any] | None = None
    error: str | None = None
    created_at: float = 0
    updated_at: float = 0
    user_id: str | None = None
    project_id: str | None = None
    project_task_id: str | None = None
    storyboard_line_id: str | None = None
    request: dict[str, Any] | None = None
    provider: str | None = None
    provider_task_id: str | None = None
    started_at: float | None = None
    provider_submitted_at: float | None = None
    idempotency_key: str | None = None
    worker_id: str | None = None
    phase: str = "queued"
    execution_lease: tuple[str, str] | None = None
    database_pool_reserved: bool = False
    attempt: int = 1
    video_metadata_probed: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": "running" if automatic_reconciliation(self) else self.status,
            "progress": self.progress,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "provider": self.provider,
            "provider_task_id": self.provider_task_id,
            "idempotency_key": self.idempotency_key,
            "phase": public_phase(self),
            "retryAllowed": self.status not in {"queued", "running"} and not needs_provider_reconciliation(self),
            "attempt": self.attempt,
        }


async def record_media_usage(session: AsyncSession, model: GenerationJobModel, usage, request_id, operation: str, provider: str, model_name: str) -> None:
    """Upsert under the generation job row lock, retaining historical request attribution."""
    record = await session.scalar(
        select(TokenUsageModel)
        .where(TokenUsageModel.generation_job_id == model.id, TokenUsageModel.request_id == request_id, TokenUsageModel.deleted_at.is_(None))
        .order_by(TokenUsageModel.created_at.desc())
        .limit(1)
    )
    if record is None and request_id:
        # Older media jobs wrote their final usage without the upstream ID.
        # Only adopt the matching final operation, never a separate failed attempt.
        record = await session.scalar(
            select(TokenUsageModel)
            .where(
                TokenUsageModel.generation_job_id == model.id, TokenUsageModel.operation == operation, TokenUsageModel.request_id.is_(None), TokenUsageModel.deleted_at.is_(None)
            )
            .order_by(TokenUsageModel.created_at.desc())
            .limit(1)
        )
        if record is not None:
            record.request_id = request_id
    if record is None:
        with attribution_context(model.generation_origin, model.agent_name, model.agent_run_id, model.test_run_id):
            record, _ = add_token_usage(
                session,
                operation=operation,
                provider=provider,
                model=model_name,
                usage=usage,
                user_id=model.user_id,
                project_id=model.project_id,
                project_task_id=model.project_task_id,
                storyboard_line_id=model.storyboard_line_id,
                generation_job_id=model.id,
                request_id=request_id,
            )
            record.id = "usage-" + uuid.uuid5(uuid.NAMESPACE_URL, f"mv/media/{model.id}/{request_id or ''}").hex
    else:
        record.operation, record.provider, record.model = operation, provider, model_name
        record.test_run_id = model.test_run_id
        record.generation_origin, record.agent_name, record.agent_run_id = model.generation_origin, model.agent_name, model.agent_run_id
        if usage is not None:
            normalized = normalize_usage(usage)
            record.input_tokens, record.output_tokens = normalized["inputTokens"], normalized["outputTokens"]
            record.cached_input_tokens, record.total_tokens = normalized["cachedInputTokens"], normalized["totalTokens"]
            record.raw_usage = normalized["raw"]


def video_occupied():
    from sqlalchemy import or_

    terminal = GenerationJobModel.request["_providerTerminalResponse"]["status"].as_string()
    return func.coalesce(func.upper(terminal), "").not_in(("SUCCEEDED", "FAILED", "CANCELLED")) & or_(
        (GenerationJobModel.status == "running") & (GenerationJobModel.phase != "storing_media"),
        GenerationJobModel.phase.in_(("manual_review", "auto_reconciling")),
        (GenerationJobModel.status == "failed") & GenerationJobModel.provider_task_id.is_not(None) & GenerationJobModel.error.contains("核查原任务"),
        (GenerationJobModel.status == "queued") & (GenerationJobModel.provider_task_id.is_not(None) | GenerationJobModel.idempotency_key.is_not(None)),
    )


async def video_capacity(db, job_id, pool, limit):
    from .worker_queues import VIDEO_POOLS, pool_column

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
        await session.flush()
        return job

    async def dispatch(self, job: Job, runner: JobRunner, *, wake: bool = True) -> None:
        """Dispatch only after the transaction that created the job has committed."""
        await cache_job(job.id, job.public())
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
                    await cache_job(job.id, job.public())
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
                from .export_state import sync_export_failure

                await sync_export_failure(session, model)
                await session.commit()
                job.updated_at = model.updated_at.timestamp()
        await cache_job(job.id, job.public())

    async def update_progress(self, job: Job, progress: int) -> None:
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
                await cache_job(job.id, job.public())
                raise JobExpiredError(job.error or "生成任务已结束")
            if model and model.status == "running" and (not job.worker_id or model.worker_id == job.worker_id):
                model.progress = job.progress
                model.phase = job.phase
                now = utcnow()
                model.heartbeat_at = now
                model.lease_expires_at = now + timedelta(seconds=settings.worker_stale_seconds)
                await session.commit()
        await cache_job(job.id, job.public())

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
        if not job.result:
            return
        if job.kind == "video" and job.result.get("videoUrl"):
            from .video_metadata import probe_video_url, provider_resolution

            request = job.request or {}
            requested = str(request.get("resolution") or "720p")
            job.result["requestedResolution"] = requested
            job.result["providerResolution"] = provider_resolution(
                str(request.get("model") or ""),
                requested,
                request.get("_capabilities") if isinstance(request.get("_capabilities"), dict) else None,
            )
            if not job.video_metadata_probed:
                try:
                    job.result.update(await probe_video_url(str(job.result["videoUrl"])))
                except Exception:
                    logger.exception("video metadata probe failed: job_id=%s", job.id)
        async with session_factory() as session:
            model = await session.get(GenerationJobModel, job.id, with_for_update=True)
            if job.worker_id and (not model or model.worker_id != job.worker_id):
                raise JobExpiredError("工单已被其他 Worker 接管，停止写入资产和用量")
            if not model or (provider_confirmed_recovery and model.deleted_at is not None):
                raise JobExpiredError("工单已删除，停止恢复")
            if model.worker_id and model.worker_id.startswith("reconcile-") and model.worker_id != job.worker_id:
                raise JobExpiredError("原工单已由自动恢复接管")
            if model.status == "succeeded":
                job.status, job.phase, job.result, job.error = "succeeded", "succeeded", model.result, None
                return
            if provider_confirmed_recovery:
                if job.worker_id and model.lease_expires_at and _timestamp(model.lease_expires_at) <= time.time():
                    raise JobExpiredError("恢复租约已失效")
                if job.worker_id and job.worker_id.startswith("reconcile-"):
                    project = await session.get(ProjectModel, job.project_id) if job.project_id else None
                    task = await session.get(ProjectTaskModel, job.project_task_id) if job.project_task_id else None
                    if (job.project_id and (not project or project.deleted_at or project.user_id != job.user_id)) or (
                        job.project_task_id and (not task or task.deleted_at or not project or task.project_id != project.id)
                    ):
                        raise JobExpiredError("项目已删除或归属已变化，停止恢复")
                line = await session.get(StoryboardLineModel, job.storyboard_line_id, with_for_update=True) if job.storyboard_line_id else None
                if job.storyboard_line_id and (not line or line.deleted_at is not None or line.project_task_id != job.project_task_id):
                    raise JobExpiredError("镜头已删除，停止恢复")
            terminal = bool(not provider_confirmed_recovery and model and model.status in {"failed", "cancelled"})
            if job.kind in {"image", "video"}:
                await record_media_usage(
                    session,
                    model,
                    job.result.get("usage"),
                    job.result.get("providerTaskId"),
                    f"generation_{job.kind}",
                    str(job.result.get("provider") or model.provider or ""),
                    str(job.result.get("model") or (job.request or {}).get("model") or ""),
                )
            if terminal:
                job.status, job.phase = model.status, model.phase
                job.error = model.error if model else job.error
            elif model.deleted_at is None and job.storyboard_line_id and job.kind == "image" and job.result.get("urls"):
                await session.execute(select(StoryboardLineModel.id).where(StoryboardLineModel.id == job.storyboard_line_id).with_for_update())
                newer_job = await session.scalar(
                    select(GenerationJobModel.id)
                    .where(
                        GenerationJobModel.storyboard_line_id == job.storyboard_line_id,
                        GenerationJobModel.kind == "image",
                        GenerationJobModel.deleted_at.is_(None),
                        GenerationJobModel.created_at > model.created_at,
                    )
                    .limit(1)
                )
                current = (
                    (
                        await session.execute(
                            select(SceneAssetModel).where(
                                SceneAssetModel.storyboard_line_id == job.storyboard_line_id, SceneAssetModel.deleted_at.is_(None), SceneAssetModel.is_current.is_(True)
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                if not newer_job:
                    for item in current:
                        item.is_current = False
                    await session.flush()
                thumbnails = job.result.get("thumbnailUrls") or []
                session.add(
                    SceneAssetModel(
                        id=f"scene-{uuid.uuid4().hex}",
                        storyboard_line_id=job.storyboard_line_id,
                        generation_job_id=job.id,
                        image_url=job.result["urls"][0],
                        image_thumbnail_url=thumbnails[0] if thumbnails else None,
                        prompt=str((job.request or {}).get("prompt") or ""),
                        is_current=not newer_job,
                    )
                )
            elif model.deleted_at is None and job.storyboard_line_id and job.kind == "video" and job.result.get("videoUrl"):
                await session.execute(select(StoryboardLineModel.id).where(StoryboardLineModel.id == job.storyboard_line_id).with_for_update())
                existing_asset = await session.scalar(select(ShotAssetModel).where(ShotAssetModel.generation_job_id == job.id, ShotAssetModel.deleted_at.is_(None)).limit(1))
                newer_job = await session.scalar(
                    select(GenerationJobModel.id)
                    .where(
                        GenerationJobModel.storyboard_line_id == job.storyboard_line_id,
                        GenerationJobModel.kind == "video",
                        GenerationJobModel.deleted_at.is_(None),
                        GenerationJobModel.created_at > model.created_at,
                    )
                    .limit(1)
                )
                make_current = not newer_job
                current = (
                    (
                        await session.execute(
                            select(ShotAssetModel).where(
                                ShotAssetModel.storyboard_line_id == job.storyboard_line_id, ShotAssetModel.deleted_at.is_(None), ShotAssetModel.is_current.is_(True)
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                for item in current:
                    if make_current:
                        item.is_current = False
                if existing_asset and make_current:
                    existing_asset.is_current = True
                request = job.request or {}
                asset_id = existing_asset.id if existing_asset else f"shot-{uuid.uuid4().hex}"
                job.result["assetId"] = asset_id
                if not existing_asset:
                    session.add(
                        ShotAssetModel(
                            id=asset_id,
                            storyboard_line_id=job.storyboard_line_id,
                            generation_job_id=job.id,
                            model_code=str(request.get("model") or "") or None,
                            cover_url=job.result["coverUrl"],
                            cover_thumbnail_url=job.result.get("coverThumbnailUrl"),
                            video_url=job.result["videoUrl"],
                            duration=float(job.result.get("duration") or 0),
                            resolution=str(request.get("resolution") or "720p"),
                            requested_resolution=str(job.result.get("requestedResolution") or request.get("resolution") or "720p"),
                            provider_resolution=str(job.result.get("providerResolution") or ""),
                            actual_width=int(job.result.get("actualWidth") or 0) or None,
                            actual_height=int(job.result.get("actualHeight") or 0) or None,
                            fps=float(job.result.get("fps") or 0) or None,
                            codec=str(job.result.get("codec") or ""),
                            actual_duration=float(job.result.get("actualDuration") or 0) or None,
                            file_size=int(job.result.get("fileSize") or 0) or None,
                            ratio=str(job.result.get("ratio") or request.get("ratio") or "16:9"),
                            prompt=str(request.get("prompt") or ""),
                            is_current=make_current,
                        )
                    )
            if not terminal and job.kind in {"image", "video"}:
                # Asset, usage and terminal state commit together; retries cannot duplicate them.
                model.status, model.phase, model.progress = "succeeded", "succeeded", 100
                model.result, model.error, model.finished_at = job.result, None, utcnow()
                if provider_confirmed_recovery:
                    model.worker_id, model.lease_expires_at, model.reconciliation_next_at = None, None, None
                from .video_billing import reconcile_video_job

                await session.flush()
                if provider_confirmed_recovery and job.kind == "video":
                    await reconcile_video_job(session, model)
            await session.commit()

    async def expire_overdue_video_jobs(self) -> int:
        """Expire execution and provider polling; locally queued work has no provider deadline."""
        now = utcnow()
        row = GenerationJobModel
        # Fall back to creation time for old running rows that predate the execution timestamps.
        execution_start = func.coalesce(row.provider_submitted_at, row.started_at, row.claimed_at, row.created_at)
        platform = or_(func.coalesce(row.provider, "") == "all-in-one", func.coalesce(row.request["model"].as_string(), "").endswith("-all-in-one"))
        expired: list[Job] = []
        async with session_factory() as session:
            rows = await session.scalars(
                select(row)
                .where(
                    row.kind == "video",
                    row.status.in_(("queued", "running")),
                    row.deleted_at.is_(None),
                    or_(row.status == "running", row.provider_task_id.is_not(None), row.idempotency_key.is_not(None)),
                    or_(
                        platform & (execution_start <= now - timedelta(seconds=ALL_IN_ONE_VIDEO_JOB_TIMEOUT_SECONDS)),
                        ~platform & (execution_start <= now - timedelta(seconds=VIDEO_JOB_TIMEOUT_SECONDS)),
                    ),
                )
                .with_for_update(skip_locked=True)
            )
            for model in rows:
                model.status = "failed"
                uncertain_submit = model.phase == "submitting_provider" or (model.idempotency_key and not model.provider_task_id)
                model.phase = "manual_review" if uncertain_submit else "failed"
                model.error = (
                    "视频生成超过2小时，已判定失败，请核查原任务"
                    if video_job_timeout_seconds(model.provider, model.request) > VIDEO_JOB_TIMEOUT_SECONDS
                    else "视频生成超过20分钟，已判定失败，请重新生成"
                )
                model.finished_at = utcnow()
                expired.append(self._from_model(model))
            await session.commit()
        for job in expired:
            await cache_job(job.id, job.public())
        return len(expired)

    async def record_provider_request(self, job: Job, payload: dict[str, Any]) -> None:
        """Save the wire payload (never authentication headers) for contract diagnosis."""
        job.request = {**(job.request or {}), "_providerRequest": _redact(payload)}
        async with session_factory() as session:
            model = await session.get(GenerationJobModel, job.id)
            if model and (not job.worker_id or model.worker_id == job.worker_id):
                model.request = job.request
                await session.commit()

    async def record_provider_response(self, job: Job, stage: str, payload: dict[str, Any]) -> None:
        """Keep the upstream response with the durable job, including failed tasks."""
        if stage not in {"submission", "terminal", "rejected_before_acceptance"}:
            raise ValueError("invalid provider response stage")
        key = "_providerTerminalResponse" if stage == "terminal" else "_providerSubmissionResponse"
        job.request = {**(job.request or {}), key: _redact(payload)}
        if stage == "terminal" and job.kind == "video" and job.provider == "all-in-one":
            from .all_in_one import confirmed_generation_failure

            if confirmed_generation_failure(job.provider_task_id, payload):
                job.request["_verifiedFailureTaskId"] = job.provider_task_id
        async with session_factory() as session:
            model = await session.get(GenerationJobModel, job.id)
            if model and (not job.worker_id or model.worker_id == job.worker_id):
                model.request = job.request
                await session.commit()

    async def set_provider_task(self, job: Job, provider: str, task_id: str, *, idempotency_key: str | None = None) -> None:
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
        await cache_job(job.id, job.public())

    def is_active(self, job_id: str) -> bool:
        return job_id in self._active

    def _from_model(self, model: GenerationJobModel) -> Job:
        return Job(
            id=model.id,
            kind=model.kind,
            status=model.status,
            progress=model.progress,
            result=model.result,
            error=model.error,
            created_at=_timestamp(model.created_at),
            updated_at=_timestamp(model.updated_at),
            user_id=model.user_id,
            project_id=model.project_id,
            project_task_id=model.project_task_id,
            storyboard_line_id=model.storyboard_line_id,
            request=model.request,
            provider=model.provider,
            provider_task_id=model.provider_task_id,
            started_at=_timestamp(model.started_at or model.claimed_at) if model.started_at or model.claimed_at else None,
            provider_submitted_at=_timestamp(model.provider_submitted_at) if model.provider_submitted_at else None,
            idempotency_key=model.idempotency_key,
            worker_id=model.worker_id,
            phase=model.phase or "queued",
            attempt=model.attempt,
        )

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
        await cache_job(job.id, job.public())

    async def mark_provider_submitting(self, job: Job) -> None:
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
        await cache_job(job.id, job.public())

    async def recover_stale_jobs(self, runner: JobRunner) -> dict[str, int]:
        """重启后恢复媒体生成任务：内存协程已丢，有供应商 taskId 且未过期的续跑轮询挽回结果，其余判败"""
        now = time.time()
        to_resume: list[Job] = []
        queued_video_ids = []
        stale_failed: list[Job] = []
        async with session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(GenerationJobModel).where(
                            GenerationJobModel.kind.in_(("image", "video")),
                            GenerationJobModel.status.in_(("queued", "running")),
                            GenerationJobModel.deleted_at.is_(None) | GenerationJobModel.provider_task_id.is_not(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for model in rows:
                if (
                    model.kind == "video"
                    and model.status == "queued"
                    and model.phase == "queued"
                    and not (model.started_at or model.claimed_at or model.idempotency_key or model.provider_task_id)
                    and (model.request or {}).get("_serverManagedBatch") is True
                ):
                    queued_video_ids.append(model.id)
                    continue
                since = model.created_at
                if model.kind == "video":
                    since = model.provider_submitted_at or model.started_at or model.claimed_at or since
                age = now - _timestamp(since)
                if model.provider_task_id and age <= RECOVERY_WINDOW_SECONDS:
                    to_resume.append(self._from_model(model))
                    continue
                model.status = "failed"
                if model.kind == "video" and not model.provider_task_id and (model.phase == "submitting_provider" or model.idempotency_key):
                    model.phase = "manual_review"
                    model.error = "服务重启时视频提交结果不确定，请核查原任务"
                else:
                    model.error = "生成任务已过期，请重新生成" if model.provider_task_id else "服务重启导致任务中断，请重新生成"
                model.finished_at = utcnow()
                stale_failed.append(self._from_model(model))
            await session.commit()
        for job in [*stale_failed, *to_resume]:
            await cache_job(job.id, job.public())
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
        await cache_job(job.id, job.public())
        asyncio.create_task(self._run(job, runner))
        return job

    async def finalize_success(self, job: Job, result: dict[str, Any]) -> Job:
        """对账确认供应商已成功：补写资产与终态"""
        if job.status != "succeeded":
            job.result = result
            job.progress, job.status, job.phase, job.error = 100, "succeeded", "succeeded", None
            await self._persist_asset(job, provider_confirmed_recovery=True)
            await cache_job(job.id, job.public())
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
        await cache_job(job.id, job.public())
        return job


_provider_generation_slots = asyncio.Semaphore(settings.provider_generation_worker_concurrency)
jobs = JobManager({"image": _provider_generation_slots, "video": _provider_generation_slots})
