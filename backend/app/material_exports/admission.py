from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.jobs import jobs
from app.material_exports.archive import _run_material_export
from app.material_exports.progress import material_export_public
from app.material_filename import material_filenames
from app.models import GenerationJobModel, MaterialExportModel, ProjectTaskModel, utcnow
from app.project_access import uid


async def check_material_export_queue(db: AsyncSession, user_id: str, incoming: int = 1) -> None:
    waiting = (
        select(func.count())
        .select_from(MaterialExportModel)
        .where(
            MaterialExportModel.user_id == user_id,
            MaterialExportModel.export_kind.in_(("materials", "project_materials")),
            MaterialExportModel.deleted_at.is_(None),
            MaterialExportModel.status == "queued",
        )
    )
    if settings.job_execution_mode == "worker":
        # The claim commits before the worker builds the manifest and publishes export progress.
        waiting = waiting.join(GenerationJobModel, GenerationJobModel.id == MaterialExportModel.generation_job_id).where(
            GenerationJobModel.status == "queued", GenerationJobModel.deleted_at.is_(None)
        )
    if await db.scalar(waiting) + incoming > max(settings.export_per_user_queue_limit, incoming):
        raise HTTPException(429, f"每个用户最多有 {settings.export_per_user_queue_limit} 个素材导出等待执行")


async def enqueue_material_exports(db: AsyncSession, user_id: str, tasks: list[ProjectTaskModel], project_batch_id: str | None = None) -> list[dict]:
    active = {
        item.project_task_id: item
        for item in await db.scalars(
            select(MaterialExportModel).where(
                MaterialExportModel.user_id == user_id,
                MaterialExportModel.project_task_id.in_([task.id for task in tasks]),
                MaterialExportModel.export_kind == "materials",
                MaterialExportModel.status.in_(("queued", "running", "cancelling")),
                MaterialExportModel.deleted_at.is_(None),
            )
        )
    }
    existing_batch = next((item.result_metadata.get("projectBatchId") for item in active.values() if item.result_metadata.get("projectBatchId")), None)
    if project_batch_id and existing_batch:
        original = await db.scalars(
            select(MaterialExportModel).where(
                MaterialExportModel.user_id == user_id,
                MaterialExportModel.project_task_id.in_([task.id for task in tasks]),
                MaterialExportModel.deleted_at.is_(None),
                MaterialExportModel.result_metadata["projectBatchId"].as_string() == existing_batch,
            )
        )
        by_task = {**active, **{item.project_task_id: item for item in original}}
        return [material_export_public(by_task[task.id]) for task in tasks if task.id in by_task]
    pending = [task for task in tasks if task.id not in active]
    created = []
    if pending:
        await check_material_export_queue(db, user_id, len(pending))
        enqueued_at = utcnow()
        names = await material_filenames(db, pending, user_id)
        await db.execute(
            update(MaterialExportModel)
            .where(
                MaterialExportModel.project_task_id.in_(names.keys()),
                MaterialExportModel.user_id == user_id,
                MaterialExportModel.export_kind == "materials",
                MaterialExportModel.deleted_at.is_(None),
                MaterialExportModel.status.in_(("failed", "cancelled")),
            )
            .values(deleted_at=enqueued_at)
        )
        exports = []
        for task in pending:
            metadata = {"downloadFilename": names[task.id]}
            if project_batch_id:
                metadata["projectBatchId"] = project_batch_id
            export_id = uid("export")
            job = await jobs.enqueue(
                db,
                "export",
                {"export_id": export_id},
                user_id=user_id,
                project_id=task.project_id,
                project_task_id=task.id,
                enqueued_at=enqueued_at,
                flush=False,
            )
            export = MaterialExportModel(id=export_id, user_id=user_id, project_task_id=task.id, result_metadata=metadata, generation_job_id=job.id)
            active[task.id] = export
            created.append(job)
            exports.append(export)
        # Insert all job parents first so the export FK is valid in PostgreSQL.
        await db.flush()
        db.add_all(exports)
        await db.commit()
    response = [material_export_public(active[task.id]) for task in tasks]
    for job in created:
        await jobs.dispatch(job, lambda item: _run_material_export(item.request["export_id"], item))
    return response
