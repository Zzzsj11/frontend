"""Durable, query-only recovery. Never creates or resubmits a provider job."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select

from . import all_in_one
from .database import session_factory
from .error_logging import redact_error_text
from .jobs import JobExpiredError, jobs, needs_provider_reconciliation, unverified_video_failure, video_query_identity
from .models import GenerationJobModel, ProjectModel, ProjectTaskModel, StoryboardLineModel, utcnow
from .redis_store import cache_job

logger = logging.getLogger(__name__)
LEASE_SECONDS = 180
LOOKUP_WINDOW = timedelta(hours=24)


async def claim(job_id: str | None = None):
    now = utcnow()
    async with session_factory() as db:
        query = (
            select(GenerationJobModel)
            .outerjoin(ProjectModel, GenerationJobModel.project_id == ProjectModel.id)
            .outerjoin(ProjectTaskModel, GenerationJobModel.project_task_id == ProjectTaskModel.id)
            .outerjoin(StoryboardLineModel, GenerationJobModel.storyboard_line_id == StoryboardLineModel.id)
            .where(
                GenerationJobModel.kind == "video",
                GenerationJobModel.status == "failed",
                GenerationJobModel.user_id.is_not(None),
                video_query_identity(),
                GenerationJobModel.deleted_at.is_(None),
                or_(unverified_video_failure(), GenerationJobModel.phase.in_(("manual_review", "auto_reconciling"))),
                or_(GenerationJobModel.lease_expires_at.is_(None), GenerationJobModel.lease_expires_at <= now),
                ProjectModel.deleted_at.is_(None),
                ProjectTaskModel.deleted_at.is_(None),
                StoryboardLineModel.deleted_at.is_(None),
                or_(GenerationJobModel.project_id.is_(None), ProjectModel.user_id == GenerationJobModel.user_id),
                or_(GenerationJobModel.project_task_id.is_(None), ProjectTaskModel.project_id == ProjectModel.id),
                or_(GenerationJobModel.storyboard_line_id.is_(None), StoryboardLineModel.project_task_id == ProjectTaskModel.id),
            )
        )
        if job_id:
            query = query.where(GenerationJobModel.id == job_id)
        else:
            query = query.where(or_(GenerationJobModel.reconciliation_next_at.is_(None), GenerationJobModel.reconciliation_next_at <= now))
        model = await db.scalar(
            query.order_by(GenerationJobModel.reconciliation_next_at.asc().nullsfirst(), GenerationJobModel.created_at)
            .with_for_update(skip_locked=True, of=GenerationJobModel)
            .limit(1)
        )
        if not model:
            return None
        if not needs_provider_reconciliation(model):
            # Legacy terminal evidence already identifies the original and its final charge.
            model.request = {**(model.request or {}), "_verifiedFailureTaskId": model.provider_task_id}
            await db.commit()
            return None
        model.worker_id = f"reconcile-{uuid.uuid4().hex}"
        model.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
        model.reconciliation_attempts += 1
        model.phase = "auto_reconciling"
        await db.commit()
        job = jobs._from_model(model)
    await cache_job(job.id, job.cache_snapshot())
    return job


async def heartbeat(job):
    while True:
        await asyncio.sleep(30)
        async with session_factory() as db:
            model = await db.get(GenerationJobModel, job.id, with_for_update=True)
            if not model or model.worker_id != job.worker_id or model.status != "failed":
                return
            model.lease_expires_at = utcnow() + timedelta(seconds=LEASE_SECONDS)
            await db.commit()


async def lock_claim(db, job):
    model = await db.get(GenerationJobModel, job.id, with_for_update=True)
    if not model or model.worker_id != job.worker_id or model.deleted_at or model.status != "failed" or model.phase != "auto_reconciling":
        raise JobExpiredError("核对任务已结束")
    return model


def lookup_deadline(job):
    return datetime.fromtimestamp(job.provider_submitted_at or job.started_at or job.created_at, timezone.utc) + LOOKUP_WINDOW


async def finish_unmatched(job):
    async with session_factory() as db:
        model = await lock_claim(db, job)
        model.request = {
            **(model.request or {}),
            "_reconciliationResolution": {
                "action": "not_found_after_24h",
                "idempotencyKey": job.idempotency_key,
                "observedAt": utcnow().isoformat(),
            },
        }
        model.phase, model.error = "failed", "按原始幂等键核对满 24 小时，平台未找到原工单，可重新生成"
        model.worker_id = model.lease_expires_at = model.reconciliation_next_at = None
        await db.commit()
        await cache_job(model.id, jobs._from_model(model).cache_snapshot())


async def adopt_platform_id(job, task_id):
    async with session_factory() as db:
        model = await lock_claim(db, job)
        model.provider, model.provider_task_id = all_in_one.PROVIDER, task_id
        await db.commit()
    job.provider, job.provider_task_id = all_in_one.PROVIDER, task_id


async def recover(job):
    from app.media_providers.protocols import validate_media_job_source
    from app.media_providers.recovery import query_provider_task, store_provider_result

    from .generation_context import run_with_context
    from .video_billing import apply_platform_video_bill, reconcile_video_job

    keeper = asyncio.create_task(heartbeat(job))
    detail = "等待平台归档完成，系统将自动恢复原视频"
    try:
        validate_media_job_source(job)

        async def query(original):
            if original.provider_task_id:
                return await query_provider_task(original.kind, original.provider_task_id, original.provider or all_in_one.PROVIDER)
            request = original.request or {}
            model = request.get("_providerModelId") or all_in_one.upstream_model(request.get("model", ""))
            return await all_in_one.lookup_original_video(original.idempotency_key, model, user_id=original.user_id)

        lookup_started = utcnow()
        data = await run_with_context(job, query)
        if not job.provider_task_id:
            if data is None:
                if lookup_started >= lookup_deadline(job):
                    await finish_unmatched(job)
                    return {"action": "failed", "providerStatus": None}
                detail = "按原始幂等键暂未找到平台工单，系统将继续核对"
                return {"action": "waiting", "providerStatus": None}
            await adopt_platform_id(job, data["id"])
        elif data.get("id") and data["id"] != job.provider_task_id:
            raise ValueError("平台响应与原工单 ID 不一致")
        status = str(data.get("status") or "").upper()
        if status in {"SUCCESS", "SUCCEEDED", "COMPLETED", "READY", "SUCCEED"}:
            result = await store_provider_result(job, data)
            await jobs.finalize_success(job, result)
            return {"action": "recovered", "providerStatus": status}
        if all_in_one.confirmed_generation_failure(job.provider_task_id, data):
            async with session_factory() as db:
                model = await lock_claim(db, job)
                billing_action = await apply_platform_video_bill(db, model.id, job.provider_task_id, data)
                model.request = {**(model.request or {}), "_providerTerminalResponse": data, "_verifiedFailureTaskId": job.provider_task_id}
                reason = data.get("failReason") or data.get("error") or f"平台已确认原视频工单状态为 {status}"
                model.error = redact_error_text(str(reason))
                model.phase = "failed"
                model.worker_id = model.lease_expires_at = model.reconciliation_next_at = None
                if billing_action == "pending":
                    await reconcile_video_job(db, model)
                await db.commit()
                await cache_job(model.id, jobs._from_model(model).cache_snapshot())
            return {"action": "failed", "providerStatus": status}
        bill = data.get("billing") or (data.get("usage") or {}).get("platformBilling") or {}
        if bill.get("status") == "expired":
            async with session_factory() as db:
                await lock_claim(db, job)
                await apply_platform_video_bill(db, job.id, job.provider_task_id, data)
                await db.commit()
        detail = f"原平台任务状态 {status or '未知'}，系统将继续自动核对，不会重复生成"
        return {"action": "waiting", "providerStatus": status}
    except JobExpiredError:
        return {"action": "skipped", "providerStatus": None}
    except Exception:
        logger.exception("original video recovery deferred: job_id=%s provider_task_id=%s", job.id, job.provider_task_id)
        detail = "查询或保存原视频暂未完成，系统将自动重试恢复，不会重复生成"
        return {"action": "deferred", "providerStatus": None}
    finally:
        keeper.cancel()
        await asyncio.gather(keeper, return_exceptions=True)
        async with session_factory() as db:
            model = await db.get(GenerationJobModel, job.id, with_for_update=True)
            if model and model.worker_id == job.worker_id and model.status == "failed":
                model.worker_id, model.lease_expires_at = None, None
                now = utcnow()
                next_query = now + timedelta(seconds=min(900, 30 * 2 ** min(model.reconciliation_attempts, 5)))
                if not model.provider_task_id and now < lookup_deadline(job):
                    next_query = min(next_query, lookup_deadline(job))
                model.reconciliation_next_at = next_query
                if model.reconciliation_attempts == 8 or model.reconciliation_attempts % 96 == 0:
                    logger.warning("视频核对持续未完成，需要人工检查 job_id=%s attempts=%s", model.id, model.reconciliation_attempts)
                model.error = detail
                await db.commit()
                await cache_job(model.id, jobs._from_model(model).cache_snapshot())


async def reconcile_one(job_id: str):
    job = await claim(job_id)
    return await recover(job) if job else {"action": "skipped", "providerStatus": None}


async def serve():
    async def lane():
        while True:
            try:
                job = await claim()
                if job:
                    await recover(job)
                    continue
            except Exception:
                logger.exception("video reconciliation sweep failed")
            await asyncio.sleep(15)

    from .video_billing import poll_pending_video_bills

    tasks = [asyncio.create_task(lane()) for _ in range(2)]
    tasks.append(asyncio.create_task(poll_pending_video_bills()))
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
