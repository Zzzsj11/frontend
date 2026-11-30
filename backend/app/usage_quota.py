from __future__ import annotations

import uuid
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .models import DailyUsageQuotaModel, GenerationJobModel, UserModel, utcnow

QUOTA_LABELS = {"chat": "Chat", "image": "图片生成", "video": "视频生成"}


def quota_date() -> date:
    try:
        timezone = ZoneInfo(settings.daily_quota_timezone)
    except ZoneInfoNotFoundError:
        timezone = ZoneInfo("Asia/Shanghai")
    return datetime.now(timezone).date()


async def consume_daily_quota(db: AsyncSession, *, user_id: str, category: str, limit: int | None = None, count: int = 1, commit: bool = True) -> int:
    """Atomically consume accepted model calls from a user's natural-day quota."""
    if count < 1:
        raise ValueError("受理数量必须大于零")
    if category not in QUOTA_LABELS:
        raise ValueError(f"未知限额分类：{category}")
    if limit is None:
        limit_column = {
            "chat": UserModel.daily_chat_limit,
            "image": UserModel.daily_image_limit,
            "video": UserModel.daily_video_limit,
        }[category]
        limit = (await db.execute(select(limit_column).where(UserModel.id == user_id, UserModel.deleted_at.is_(None)))).scalar_one_or_none()
        if limit is None:
            raise HTTPException(404, "用户不存在")
    now = utcnow()
    usage_date = quota_date()
    consumed = None
    if count <= limit:
        result = await db.execute(
            text(
                """
                INSERT INTO daily_usage_quotas
                    (id, user_id, usage_date, category, usage_count, created_at, updated_at, deleted_at)
                VALUES (:id, :user_id, :usage_date, :category, :count, :now, :now, NULL)
                ON CONFLICT (user_id, usage_date, category) DO UPDATE
                SET usage_count = daily_usage_quotas.usage_count + :count,
                    updated_at = :now
                WHERE daily_usage_quotas.usage_count + :count <= :limit
                  AND daily_usage_quotas.deleted_at IS NULL
                RETURNING usage_count
                """
            ),
            {
                "id": f"quota-{uuid.uuid4().hex}",
                "user_id": user_id,
                "usage_date": usage_date,
                "count": count,
                "category": category,
                "limit": limit,
                "now": now,
            },
        )
        consumed = result.scalar_one_or_none()
    if consumed is None:
        if count > 1:
            used = await db.scalar(
                select(DailyUsageQuotaModel.usage_count).where(
                    DailyUsageQuotaModel.user_id == user_id,
                    DailyUsageQuotaModel.category == category,
                    DailyUsageQuotaModel.usage_date == usage_date,
                    DailyUsageQuotaModel.deleted_at.is_(None),
                )
            )
            await db.rollback()
            raise HTTPException(429, f"本次需要 {count} 次{QUOTA_LABELS[category]}额度，今日剩余 {max(0, limit - (used or 0))} 次（上限 {limit} 次）")
        await db.rollback()
        raise HTTPException(429, f"今日{QUOTA_LABELS[category]}调用量已达到上限（{limit}次），请明日再试")
    if commit:
        await db.commit()
    return int(consumed)


async def reserve_video_admission(db: AsyncSession, user_id: str, count: int = 1, *, already_enqueued: bool = False) -> None:
    """Reserve one batch under the owner lock, in the same transaction as its jobs."""
    limit = await db.scalar(select(UserModel.daily_video_limit).where(UserModel.id == user_id, UserModel.deleted_at.is_(None)).with_for_update())
    if limit is None:
        raise HTTPException(404, "用户不存在")
    # A lease recovery can put an executing job back in queued to resume its original submission.
    row = GenerationJobModel
    waiting = await db.scalar(
        select(func.count())
        .select_from(row)
        .where(
            row.user_id == user_id,
            row.kind == "video",
            row.status == "queued",
            row.deleted_at.is_(None),
            row.claimed_at.is_(None),
            row.started_at.is_(None),
            row.provider_task_id.is_(None),
            row.idempotency_key.is_(None),
        )
    )
    if already_enqueued:
        # Legacy batch admission discovers the exact new count after deduplicating and flushing.
        waiting -= count
    available = settings.video_queue_limit_per_user - waiting
    if count > available:
        raise HTTPException(429, f"本次需要排队 {count} 个视频，当前可用 {max(0, available)} 个名额（排队上限 {settings.video_queue_limit_per_user} 个）")
    await consume_daily_quota(db, user_id=user_id, category="video", count=count, limit=limit, commit=False)
