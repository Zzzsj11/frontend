from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.database import database_session
from app.models import ProjectCastModel, StoryboardLineCastModel, StoryboardLineModel, utcnow
from app.project_access import owned_task, uid, visible_humans
from app.schemas import CastUpdate

router = APIRouter(prefix="/api")


@router.put("/tasks/{task_id}/cast")
async def replace_cast(task_id: str, payload: CastUpdate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    task = await owned_task(db, user.id, task_id)
    await db.refresh(task, with_for_update=True)
    ids = list(dict.fromkeys(payload.digital_human_ids))
    visible = await visible_humans(db, user.id, ids) if ids else []
    if {item.id for item in visible} != set(ids):
        raise HTTPException(422, "包含不可用角色")
    old = {
        item.digital_human_id: item
        for item in (await db.scalars(select(ProjectCastModel).where(ProjectCastModel.project_task_id == task_id, ProjectCastModel.deleted_at.is_(None)))).all()
    }
    removed = old.keys() - set(ids)
    if removed:
        now = utcnow()
        for human_id in removed:
            old[human_id].deleted_at = now
        lines = select(StoryboardLineModel.id).where(StoryboardLineModel.project_task_id == task_id, StoryboardLineModel.deleted_at.is_(None))
        await db.execute(
            update(StoryboardLineCastModel)
            .where(StoryboardLineCastModel.storyboard_line_id.in_(lines), StoryboardLineCastModel.digital_human_id.in_(removed), StoryboardLineCastModel.deleted_at.is_(None))
            .values(deleted_at=now)
        )
    for index, human_id in enumerate(ids):
        if human_id in old:
            old[human_id].sort_order = index
        else:
            db.add(ProjectCastModel(id=uid("cast"), project_task_id=task_id, digital_human_id=human_id, sort_order=index))
    await db.commit()
    return {"cast": ids}
