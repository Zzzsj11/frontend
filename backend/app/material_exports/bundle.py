from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.auth import CurrentUser
from app.database import database_session
from app.jobs import jobs
from app.material_exports.admission import check_material_export_queue
from app.material_exports.bundle_execution import run_project_material_bundle
from app.material_exports.progress import material_export_public
from app.material_filename import material_filenames, zip_filename
from app.models import GenerationJobModel, MaterialExportModel, ProjectTaskModel, UserModel, utcnow
from app.project_access import owned_project, uid
from app.project_progress import video_progress_by_task
from app.storage import is_user_owned_tos_url

router = APIRouter(prefix="/api")


async def project_export_inputs(db: AsyncSession, user_id: str, project_id: str):
    project = await owned_project(db, user_id, project_id)
    tasks = list(
        await db.scalars(
            select(ProjectTaskModel)
            .options(load_only(ProjectTaskModel.id, ProjectTaskModel.title, ProjectTaskModel.project_id))
            .where(ProjectTaskModel.project_id == project_id, ProjectTaskModel.deleted_at.is_(None))
            .order_by(ProjectTaskModel.sort_order, ProjectTaskModel.created_at, ProjectTaskModel.id)
        )
    )
    if not tasks:
        raise HTTPException(409, "主项目暂无子项目")
    progress = await video_progress_by_task(db, [task.id for task in tasks])
    missing = []
    for task in tasks:
        counts = progress.get(task.id)
        if not counts:
            missing.append(f"子项目「{task.title}」暂无视频任务，请完成后再进行导出")
        elif counts["completed"] < counts["total"]:
            count = counts["total"] - counts["completed"]
            missing.append(f"子项目「{task.title}」还有{count}个子任务没有完成，请完成后再进行导出")
    if missing:
        raise HTTPException(409, "\n".join(missing))
    return project, tasks


@router.get("/projects/{project_id}/material-exports/plan")
async def plan_project_material_exports(project_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    _, tasks = await project_export_inputs(db, user.id, project_id)
    return {"taskIds": [task.id for task in tasks]}


def project_zip_members(archives: list[tuple[str, str]]) -> list[dict]:
    members = []
    used = set()
    for name, url in archives:
        candidate = name
        suffix = 2
        while candidate.casefold() in used:
            tail = f" ({suffix})"
            candidate = name[:-4].encode()[: 240 - len(tail)].decode("utf-8", "ignore") + tail + ".zip"
            suffix += 1
        used.add(candidate.casefold())
        members.append({"arcname": candidate, "url": url})
    return members


@router.post("/projects/{project_id}/material-exports/bundle", status_code=202)
async def create_project_material_bundle(project_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    await db.scalar(select(UserModel).where(UserModel.id == user.id).with_for_update())
    project, tasks = await project_export_inputs(db, user.id, project_id)
    exports = MaterialExportModel
    rows = await db.scalars(
        select(exports)
        .where(
            exports.user_id == user.id,
            exports.deleted_at.is_(None),
            exports.export_kind == "materials",
            exports.status == "ready",
            exports.project_task_id.in_([task.id for task in tasks]),
        )
        .order_by(exports.created_at, exports.id)
    )
    latest = {row.project_task_id: row for row in rows}
    missing_names = [task for task in tasks if (row := latest.get(task.id)) and not ((row.result_metadata or {}).get("downloadFilename") or "").endswith(".zip")]
    fallback_names = await material_filenames(db, missing_names, user.id) if missing_names else {}
    ids, inputs = [], []
    for task in tasks:
        row = latest.get(task.id)
        if not row or row.status != "ready" or not row.archive_url:
            raise HTTPException(409, f"子项目「{task.title}」的素材包尚未就绪，请先导出全部")
        if not is_user_owned_tos_url(row.archive_url, user.id):
            raise HTTPException(422, f"无法识别子项目「{task.title}」的素材包存储地址")
        original = (row.result_metadata or {}).get("downloadFilename")
        inputs.append((zip_filename([], {}, original[:-4]) if original and original.endswith(".zip") else fallback_names[task.id], row.archive_url))
        ids.append(row.id)

    filename = zip_filename([], {}, project.name)
    prior = await db.scalars(
        select(exports)
        .join(GenerationJobModel, GenerationJobModel.id == exports.generation_job_id)
        .where(exports.user_id == user.id, exports.deleted_at.is_(None), exports.export_kind == "project_materials", GenerationJobModel.project_id == project_id)
        .order_by(exports.created_at.desc(), exports.id)
    )
    for row in prior:
        if row.input_snapshot.get("exportIds") == ids and row.result_metadata.get("downloadFilename") == filename and row.status in {"queued", "running", "ready"}:
            return material_export_public(row)
        if row.status in {"queued", "running", "cancelling"}:
            raise HTTPException(409, "该主项目正在打包，请稍后重试")
        if row.status != "ready":
            row.deleted_at = utcnow()

    await check_material_export_queue(db, user.id)
    members = project_zip_members(inputs)
    for member, task in zip(members, tasks, strict=True):
        child = latest[task.id]
        identity = (child.result_metadata or {}).get("archiveIdentity")
        if identity:
            member["archiveIdentity"] = identity
        size = child.archive_size
        if size and size > 0:
            member["bytes"] = size
    entry = exports(
        id=uid("export"),
        user_id=user.id,
        project_task_id=tasks[0].id,
        export_kind="project_materials",
        input_snapshot={"exportIds": ids, "taskIds": sorted(latest), "members": members},
        result_metadata={"downloadFilename": filename, "projectBatchId": uid("batch")},
    )
    db.add(entry)
    await db.flush()
    export_id = entry.id
    job = await jobs.enqueue(db, "export", {"export_id": export_id, "project_bundle": True}, user_id=user.id, project_id=project_id, project_task_id=tasks[0].id)
    entry.generation_job_id = job.id
    await db.commit()
    await jobs.dispatch(job, lambda item: run_project_material_bundle(export_id, item))
    await db.refresh(entry)
    return material_export_public(entry)
