from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DigitalHumanModel, GenerationJobModel, UserModel
from app.project_access import owned_line, owned_task
from app.storage import is_platform_storage_host, is_user_owned_tos_url


async def generation_context(
    user: UserModel, task_id: str | None, line_id: str | None, db: AsyncSession, *, lock_selection: bool = False
) -> tuple[str | None, str | None, str | None]:
    if not task_id and not line_id:
        return None, None, None
    if line_id:
        line = await owned_line(db, user.id, line_id, lock_selection=lock_selection)
        task = await owned_task(db, user.id, line.project_task_id)
        if task_id and task.id != task_id:
            raise HTTPException(422, "分镜不属于指定子项目")
    else:
        task = await owned_task(db, user.id, task_id or "")
    return task.project_id, task.id, line_id


async def _check_concurrency(db: AsyncSession, user_id: str, kind: str, limit: int) -> None:
    """检查单用户同类型生成任务的并发数，超限抛出 429。"""

    count = (
        await db.execute(
            select(func.count(GenerationJobModel.id)).where(
                GenerationJobModel.user_id == user_id,
                GenerationJobModel.kind == kind,
                GenerationJobModel.deleted_at.is_(None),
                GenerationJobModel.status.in_(("queued", "running")),
            )
        )
    ).scalar_one()
    if count >= limit:
        label = "视频" if kind == "video" else "图片"
        raise HTTPException(429, f"同时进行的{label}生成已达上限（{limit}个），请等待部分任务完成后再提交")


async def validate_platform_references(db: AsyncSession, user_id: str, urls: list[str]) -> None:
    try:
        private = {url for url in urls if is_platform_storage_host(url) and not is_user_owned_tos_url(url, user_id)}
    except ValueError as exc:
        raise HTTPException(422, "参考素材地址无效") from exc
    if not private:
        return
    rows = (
        await db.execute(
            select(DigitalHumanModel.avatar_url, DigitalHumanModel.avatar_thumbnail_url).where(
                DigitalHumanModel.scope == "system",
                DigitalHumanModel.deleted_at.is_(None),
                DigitalHumanModel.status == "active",
                or_(DigitalHumanModel.avatar_url.in_(private), DigitalHumanModel.avatar_thumbnail_url.in_(private)),
            )
        )
    ).all()
    if private.difference(url for row in rows for url in row):
        raise HTTPException(422, "平台参考素材必须属于当前用户或系统人物")
