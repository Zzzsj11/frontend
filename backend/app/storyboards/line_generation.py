from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_attribution import require_generation_attribution
from app.auth import CurrentUser
from app.database import database_session
from app.models import StoryboardLineModel
from app.project_access import owned_task
from app.schemas import StoryboardLineGenerate, StoryboardLinesBatchGenerate
from app.storyboards.line_admission import _submit_storyboard_lines

router = APIRouter(prefix="/api")


@router.post("/tasks/{task_id}/storyboard-lines/{line_id}/generate", dependencies=[Depends(require_generation_attribution)])
async def generate_one_storyboard_line(task_id: str, line_id: str, payload: StoryboardLineGenerate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    return (await _submit_storyboard_lines(db, task_id, [line_id], payload.force, user))[0]


@router.post("/tasks/{task_id}/storyboard-lines/generate-batch", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def generate_storyboard_lines_batch(task_id: str, payload: StoryboardLinesBatchGenerate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    line_ids = list(dict.fromkeys(payload.line_ids))
    if not line_ids:
        raise HTTPException(422, "至少选择一条分镜")
    results = await _submit_storyboard_lines(db, task_id, line_ids, payload.force, user, batch=True)
    return {"taskId": task_id, "jobs": [{**row, "storyboard_line_id": line_id} for row, line_id in zip(results, line_ids)], "count": len(results)}


@router.post("/tasks/{task_id}/storyboard/retry-failed", dependencies=[Depends(require_generation_attribution)])
async def reset_failed_storyboard_lines(task_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    task = await owned_task(db, user.id, task_id)
    failed = list(
        (
            await db.execute(
                select(StoryboardLineModel).where(
                    StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.generation_status == "failed", StoryboardLineModel.deleted_at.is_(None)
                )
            )
        )
        .scalars()
        .all()
    )
    for line in failed:
        line.generation_status, line.generation_error = "pending", None
    task.status = "generating"
    await db.commit()
    return {"ok": True, "lineIds": [line.id for line in failed]}
