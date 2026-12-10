from __future__ import annotations

import time
from datetime import timedelta

from sqlalchemy import func, or_, select

from app.job_runtime.state import Job, _timestamp, job_from_row

from ..database import session_factory
from ..generation_constraints import ALL_IN_ONE_VIDEO_JOB_TIMEOUT_SECONDS, video_job_timeout_seconds
from ..models import GenerationJobModel, utcnow
from ..redis_store import cache_job

RECOVERY_WINDOW_SECONDS = 2 * 3600


VIDEO_JOB_TIMEOUT_SECONDS = 20 * 60


async def expire_overdue_video_jobs() -> int:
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
            expired.append(job_from_row(model))
        await session.commit()
    for job in expired:
        await cache_job(job.id, job.cache_snapshot())
    return len(expired)


async def collect_stale_jobs() -> tuple[list[Job], list[Job], list[str]]:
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
                to_resume.append(job_from_row(model))
                continue
            model.status = "failed"
            if model.kind == "video" and not model.provider_task_id and (model.phase == "submitting_provider" or model.idempotency_key):
                model.phase = "manual_review"
                model.error = "服务重启时视频提交结果不确定，请核查原任务"
            else:
                model.error = "生成任务已过期，请重新生成" if model.provider_task_id else "服务重启导致任务中断，请重新生成"
            model.finished_at = utcnow()
            stale_failed.append(job_from_row(model))
        await session.commit()
    for job in [*stale_failed, *to_resume]:
        await cache_job(job.id, job.cache_snapshot())
    return to_resume, stale_failed, queued_video_ids
