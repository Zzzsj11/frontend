"""Compact sidebar progress, shared with the project directory's initial snapshot."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .auth import CurrentUser
from .database import database_session
from .models import ProjectModel, ProjectTaskModel, ShotAssetModel, StoryboardLineModel

router = APIRouter(prefix="/api")


async def video_progress_by_task(db: AsyncSession, task_ids: list[str]) -> dict[str, dict]:
    if not task_ids:
        return {}
    line = StoryboardLineModel
    asset = ShotAssetModel
    has_video = (
        select(asset.id)
        .where(
            asset.storyboard_line_id == line.id,
            asset.deleted_at.is_(None),
            asset.video_url != "",
        )
        .exists()
    )
    rows = await db.execute(
        select(line.project_task_id, func.count(), func.sum(case((has_video, 1), else_=0)))
        .where(line.project_task_id.in_(task_ids), line.deleted_at.is_(None))
        .group_by(line.project_task_id)
    )
    return {task_id: {"total": total, "completed": completed} for task_id, total, completed in rows}


@router.get("/sidebar/video-progress")
async def sidebar_video_progress(
    user: CurrentUser,
    after: str = Query("", max_length=120),
    limit: int = Query(500, ge=1, le=500),
    db: AsyncSession = Depends(database_session),
) -> dict:
    tasks = (
        select(ProjectTaskModel.id)
        .join(ProjectModel, ProjectModel.id == ProjectTaskModel.project_id)
        .where(
            ProjectModel.user_id == user.id,
            ProjectModel.deleted_at.is_(None),
            ProjectTaskModel.deleted_at.is_(None),
        )
    )
    if after:
        tasks = tasks.where(ProjectTaskModel.id > after)
    ids = list((await db.scalars(tasks.order_by(ProjectTaskModel.id).limit(limit + 1))).all())
    page = ids[:limit]
    counts = await video_progress_by_task(db, page)
    return {
        "progress": {task_id: counts.get(task_id, {"total": 0, "completed": 0}) for task_id in page},
        "nextCursor": page[-1] if len(ids) > limit else None,
    }
