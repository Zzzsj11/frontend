from __future__ import annotations

import asyncio
import json
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser, stream_session_active
from app.database import database_session, session_factory
from app.export_notifications import export_notifications
from app.image_download import sign_attachment_url
from app.material_exports.admission import enqueue_material_exports
from app.material_exports.bundle import project_export_inputs
from app.material_exports.progress import material_export_public
from app.material_filename import material_filename
from app.models import GenerationJobModel, MaterialExportModel, ProjectTaskModel, UserModel, utcnow
from app.project_access import owned_project, owned_task, uid
from app.storage import is_user_owned_tos_url

router = APIRouter(prefix="/api")


@router.post("/tasks/{task_id}/material-exports", status_code=202)
async def create_material_export(task_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session), project_batch: bool = False) -> dict:
    # 用户级锁同时保护跨任务导出配额和同任务去重。
    await db.scalar(select(UserModel).where(UserModel.id == user.id).with_for_update())
    task = await owned_task(db, user.id, task_id)
    if project_batch:
        await project_export_inputs(db, user.id, task.project_id)
    return (await enqueue_material_exports(db, user.id, [task]))[0]


@router.get("/projects/{project_id}/material-exports")
async def get_project_material_exports(
    project_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session), include_active_bundle: bool = False, include_cancelled_bundle: bool = False
) -> list[dict]:
    await owned_project(db, user.id, project_id)
    exports = MaterialExportModel
    tasks = ProjectTaskModel
    rows = await db.scalars(
        select(exports)
        .join(tasks, tasks.id == exports.project_task_id)
        .where(
            tasks.project_id == project_id,
            tasks.deleted_at.is_(None),
            exports.user_id == user.id,
            exports.export_kind == "materials",
            exports.deleted_at.is_(None),
        )
        .order_by(tasks.sort_order, tasks.created_at, tasks.id, exports.created_at.desc(), exports.id.desc())
    )
    latest = {}
    for row in rows:
        latest.setdefault(row.project_task_id, row)
    output = [material_export_public(row) for row in latest.values()]
    if include_active_bundle or include_cancelled_bundle:
        bundle = await db.scalar(
            select(exports)
            .join(GenerationJobModel, GenerationJobModel.id == exports.generation_job_id)
            .where(
                exports.user_id == user.id,
                GenerationJobModel.project_id == project_id,
                exports.deleted_at.is_(None),
                exports.export_kind == "project_materials",
            )
            .order_by(exports.created_at.desc(), exports.id.desc())
            .limit(1)
        )
        if bundle and ((include_active_bundle and bundle.status in {"queued", "running", "cancelling"}) or (include_cancelled_bundle and bundle.status == "cancelled")):
            output.append(material_export_public(bundle))
    return output


@router.post("/projects/{project_id}/material-exports/{batch_id}/cancel")
async def cancel_project_material_exports(project_id: str, batch_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> list[dict]:
    await db.scalar(select(UserModel).where(UserModel.id == user.id).with_for_update())
    await owned_project(db, user.id, project_id)
    exports = MaterialExportModel
    jobs_model = GenerationJobModel
    rows = (
        await db.execute(
            select(jobs_model, exports)
            .join(exports, exports.generation_job_id == jobs_model.id)
            .where(
                jobs_model.user_id == user.id,
                jobs_model.project_id == project_id,
                jobs_model.kind == "export",
                jobs_model.deleted_at.is_(None),
                exports.user_id == user.id,
                exports.deleted_at.is_(None),
                exports.export_kind.in_(("materials", "project_materials")),
                exports.result_metadata["projectBatchId"].as_string() == batch_id,
            )
            .order_by(jobs_model.id)
            .with_for_update(of=jobs_model)
        )
    ).all()
    if not rows:
        raise HTTPException(404, "导出批次不存在")
    now = utcnow()
    for job, item in rows:
        if item.status not in {"queued", "running", "cancelling"} or job.status not in {"queued", "running"}:
            continue
        if job.status == "queued":
            item.status, item.stage, item.finished_at = "cancelled", "已取消", now
            job.status, job.phase, job.finished_at = "cancelled", "cancelled", now
        elif job.phase != "cancelling":
            item.status, item.stage = "cancelling", "停止素材传输"
            item.result_metadata = {**item.result_metadata, "cancelRequestedAt": now.isoformat()}
            job.phase = "cancelling"
            if db.get_bind().dialect.name == "postgresql":
                await db.execute(select(func.pg_notify("material_export_cancel", job.id)))
    await db.commit()
    return [material_export_public(item) for _, item in rows]


@router.post("/projects/{project_id}/material-exports", status_code=202)
async def create_project_material_exports(project_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> list[dict]:
    await db.scalar(select(UserModel).where(UserModel.id == user.id).with_for_update())
    _, tasks = await project_export_inputs(db, user.id, project_id)
    return await enqueue_material_exports(db, user.id, tasks, project_batch_id=uid("batch"))


@router.get("/tasks/{task_id}/material-exports")
async def list_material_exports(task_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> list[dict]:
    await owned_task(db, user.id, task_id)
    items = list(
        (
            await db.execute(
                select(MaterialExportModel)
                .where(
                    MaterialExportModel.user_id == user.id,
                    MaterialExportModel.project_task_id == task_id,
                    MaterialExportModel.deleted_at.is_(None),
                    MaterialExportModel.export_kind != "project_materials",
                )
                .order_by(MaterialExportModel.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return [material_export_public(item) for item in items]


@router.get("/material-exports/{export_id}")
async def get_material_export(export_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    item = await db.get(MaterialExportModel, export_id)
    if not item or item.deleted_at is not None or item.user_id != user.id:
        raise HTTPException(404, "导出任务不存在")
    return material_export_public(item)


@router.get("/material-exports/{export_id}/download")
async def material_download(export_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    export = await db.get(MaterialExportModel, export_id)
    if not export or export.user_id != user.id or export.deleted_at is not None or export.export_kind not in {"materials", "project_materials"}:
        raise HTTPException(404, "素材导出不存在")
    if export.status != "ready" or not export.archive_url:
        raise HTTPException(409, "素材包尚未就绪")
    if not is_user_owned_tos_url(export.archive_url, user.id):
        raise HTTPException(422, "无法识别素材包存储地址")
    if export.export_kind == "project_materials":
        job = await db.get(GenerationJobModel, export.generation_job_id)
        if not job or not job.project_id:
            raise HTTPException(404, "主项目素材包不存在")
        _, tasks = await project_export_inputs(db, user.id, job.project_id)
        if export.input_snapshot.get("taskIds") != sorted(task.id for task in tasks):
            raise HTTPException(409, "主项目的子项目已变化，请重新点击下载全部")
    filename = (export.result_metadata or {}).get("downloadFilename")
    if not filename:
        task = await owned_task(db, user.id, export.project_task_id)
        filename = await material_filename(db, task, user.id)
    disposition = "attachment; filename=materials.zip; filename*=UTF-8''" + quote(filename, safe="")
    return {"url": await sign_attachment_url(export.archive_url, disposition)}


@router.get("/material-exports/{export_id}/events")
async def material_export_events(export_id: str, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> StreamingResponse:
    item = await db.get(MaterialExportModel, export_id)
    if not item or item.deleted_at is not None or item.user_id != user.id:
        raise HTTPException(404, "导出任务不存在")

    await db.close()

    async def stream():
        changed = export_notifications.subscribe(export_id)
        last = None
        refresh = True
        try:
            while not await request.is_disconnected() and await stream_session_active(request, user.id):
                listening = await export_notifications.ensure_connected()
                if refresh or changed.is_set() or not listening:
                    changed.clear()
                    async with session_factory() as session:
                        current = await session.get(MaterialExportModel, export_id)
                    if not current or current.deleted_at is not None or current.user_id != user.id:
                        return
                    marker = (current.status, current.progress, current.stage, current.updated_at)
                    if marker != last:
                        payload = {"type": "export", "export": material_export_public(current)}
                        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                        last = marker
                    if current.status in {"ready", "failed", "cancelled"}:
                        return
                refresh = not listening
                try:
                    await asyncio.wait_for(changed.wait(), timeout=15 if listening else 2)
                except TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            export_notifications.unsubscribe(export_id, changed)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
