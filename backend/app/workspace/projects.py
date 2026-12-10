from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import case, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.auth import CurrentUser
from app.database import database_session
from app.models import MaterialExportModel, ProjectAudioAssetModel, ProjectModel, ProjectTaskModel, utcnow
from app.project_access import owned_project, uid
from app.project_progress import video_progress_by_task
from app.schemas import ProjectCreate, ProjectUpdate, TaskCreate
from app.workspace.project_records import project_json, soft_delete_task_tree, task_json

router = APIRouter(prefix="/api")


@router.get("/projects")
async def list_projects(user: CurrentUser, db: AsyncSession = Depends(database_session), limit: int = 100, offset: int = 0) -> list[dict]:
    projects = list(
        (
            await db.execute(
                select(ProjectModel)
                .where(ProjectModel.user_id == user.id, ProjectModel.deleted_at.is_(None))
                .order_by(ProjectModel.sort_order, ProjectModel.updated_at.desc(), ProjectModel.id)
                .limit(max(1, min(limit, 200)))
                .offset(max(0, offset))
            )
        )
        .scalars()
        .all()
    )
    if not projects:
        return []
    tasks = list(
        (
            await db.execute(
                select(ProjectTaskModel)
                .options(
                    load_only(
                        ProjectTaskModel.id,
                        ProjectTaskModel.project_id,
                        ProjectTaskModel.title,
                        ProjectTaskModel.storyboard_type,
                        ProjectTaskModel.status,
                        ProjectTaskModel.updated_at,
                    )
                )
                .where(ProjectTaskModel.project_id.in_([p.id for p in projects]), ProjectTaskModel.deleted_at.is_(None))
                .order_by(ProjectTaskModel.sort_order, ProjectTaskModel.created_at)
            )
        )
        .scalars()
        .all()
    )
    progress = await video_progress_by_task(db, [task.id for task in tasks])
    by_project: dict[str, list[dict]] = {}
    for task in tasks:
        by_project.setdefault(task.project_id, []).append(
            {
                "id": task.id,
                "projectId": task.project_id,
                "title": task.title,
                "storyboardType": task.storyboard_type,
                "videoProgress": progress.get(task.id, {"total": 0, "completed": 0}),
                "status": task.status,
                "updatedAt": task.updated_at.isoformat(),
            }
        )
    export_projects = await db.execute(
        select(ProjectTaskModel.project_id, (MaterialExportModel.status == "cancelled").label("cancelled"))
        .join(MaterialExportModel, MaterialExportModel.project_task_id == ProjectTaskModel.id)
        .where(
            ProjectTaskModel.project_id.in_([project.id for project in projects]),
            ProjectTaskModel.deleted_at.is_(None),
            MaterialExportModel.user_id == user.id,
            MaterialExportModel.export_kind.in_(("materials", "project_materials")),
            MaterialExportModel.deleted_at.is_(None),
            MaterialExportModel.status.in_(("queued", "running", "cancelling", "cancelled")),
        )
        .distinct()
    )
    active_export_projects, cancelled_export_projects = set(), set()
    for project_id, cancelled in export_projects:
        (cancelled_export_projects if cancelled else active_export_projects).add(project_id)
    return [
        {
            **project_json(project),
            "tasks": by_project.get(project.id, []),
            **({"hasActiveMaterialExports": True} if project.id in active_export_projects else {}),
            **({"hasCancelledMaterialExports": True} if project.id in cancelled_export_projects else {}),
        }
        for project in projects
    ]


class ReorderRequest(BaseModel):
    order: list[str]


async def apply_sort_order(db: AsyncSession, model, order: list[str], scope) -> None:
    # Keep the last submitted position for duplicate IDs, matching single-row updates.
    positions = list({item_id: position for position, item_id in enumerate(order)}.items())
    for start in range(0, len(positions), 200):
        batch = dict(positions[start : start + 200])
        await db.execute(
            update(model)
            .where(scope, model.deleted_at.is_(None), model.id.in_(list(batch)))
            .values(sort_order=case(batch, value=model.id))
            .execution_options(synchronize_session=False)
        )


@router.patch("/projects/reorder")
async def reorder_projects(payload: ReorderRequest, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    """批量更新歌曲项目的排序。{order: ["id1","id2",...]}"""
    await apply_sort_order(db, ProjectModel, payload.order, ProjectModel.user_id == user.id)
    await db.commit()
    return {"ok": True}


@router.patch("/projects/{project_id}/tasks/reorder")
async def reorder_tasks(project_id: str, payload: ReorderRequest, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    """批量更新子项目的排序。{order: ["id1","id2",...]}"""
    await owned_project(db, user.id, project_id)
    await apply_sort_order(db, ProjectTaskModel, payload.order, ProjectTaskModel.project_id == project_id)
    await db.commit()
    return {"ok": True}


@router.post("/projects", status_code=201)
async def create_project(payload: ProjectCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    item = ProjectModel(id=uid("project"), user_id=user.id, **payload.model_dump())
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return project_json(item)


@router.patch("/projects/{project_id}")
async def update_project(project_id: str, payload: ProjectUpdate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    item = await owned_project(db, user.id, project_id)
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(item, key, value)
    await db.commit()
    await db.refresh(item)
    return project_json(item)


@router.delete("/projects/{project_id}")
async def delete_project(project_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    item = await owned_project(db, user.id, project_id)
    now = utcnow()
    item.deleted_at = now
    task_ids = list((await db.execute(select(ProjectTaskModel.id).where(ProjectTaskModel.project_id == item.id, ProjectTaskModel.deleted_at.is_(None)))).scalars().all())
    await soft_delete_task_tree(db, task_ids, now)
    await db.execute(
        update(ProjectAudioAssetModel).where(ProjectAudioAssetModel.project_id == item.id, ProjectAudioAssetModel.deleted_at.is_(None)).values(deleted_at=now, is_current=False)
    )
    await db.commit()
    return {"ok": True}


@router.post("/projects/{project_id}/tasks", status_code=201)
async def create_task(project_id: str, payload: TaskCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    await owned_project(db, user.id, project_id)
    data = payload.model_dump()
    for server_field in ("creationRequestDigest", "creationBatchId", "serverManaged"):
        data["storyboard_config"].pop(server_field, None)
    item = ProjectTaskModel(id=uid("task"), project_id=project_id, **data)
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return task_json(item)
