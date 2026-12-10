from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy import case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DigitalHumanModel, ProjectModel, ProjectTaskModel, StoryboardLineModel


def uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


async def owned_project(db: AsyncSession, user_id: str, project_id: str) -> ProjectModel:
    result = await db.execute(select(ProjectModel).where(ProjectModel.id == project_id, ProjectModel.user_id == user_id, ProjectModel.deleted_at.is_(None)))
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404, "项目不存在")
    return item


def owned_task_query(user_id: str, task_id: str):
    return (
        select(ProjectTaskModel)
        .join(ProjectModel, ProjectModel.id == ProjectTaskModel.project_id)
        .where(
            ProjectTaskModel.id == task_id,
            ProjectTaskModel.deleted_at.is_(None),
            ProjectModel.user_id == user_id,
            ProjectModel.deleted_at.is_(None),
        )
    )


async def owned_task(db: AsyncSession, user_id: str, task_id: str) -> ProjectTaskModel:
    result = await db.execute(owned_task_query(user_id, task_id))
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404, "子项目不存在")
    return item


async def owned_line(db: AsyncSession, user_id: str, line_id: str, *, lock_selection: bool = False) -> StoryboardLineModel:
    query = (
        select(StoryboardLineModel)
        .join(ProjectTaskModel, ProjectTaskModel.id == StoryboardLineModel.project_task_id)
        .join(ProjectModel, ProjectModel.id == ProjectTaskModel.project_id)
        .where(
            StoryboardLineModel.id == line_id,
            StoryboardLineModel.deleted_at.is_(None),
            ProjectTaskModel.deleted_at.is_(None),
            ProjectModel.user_id == user_id,
            ProjectModel.deleted_at.is_(None),
        )
    )
    if lock_selection:
        # Hold the saved settings and their active ownership chain until video admission commits.
        query = query.with_for_update(read=True).execution_options(populate_existing=True)
    item = await db.scalar(query)
    if not item:
        raise HTTPException(404, "分镜不存在")
    return item


def visible_humans_query(user_id: str, ids: list[str] | None = None):
    query = (
        select(DigitalHumanModel)
        .where(
            DigitalHumanModel.deleted_at.is_(None),
            DigitalHumanModel.status == "active",
            or_(DigitalHumanModel.scope == "system", DigitalHumanModel.user_id == user_id),
        )
        .order_by(
            case((DigitalHumanModel.scope == "private", 0), else_=1),
            DigitalHumanModel.created_at.desc(),
        )
    )
    if ids is not None:
        query = query.where(DigitalHumanModel.id.in_(ids))
    return query


async def visible_humans(db: AsyncSession, user_id: str, ids: list[str] | None = None) -> list[DigitalHumanModel]:
    return list(await db.scalars(visible_humans_query(user_id, ids)))
