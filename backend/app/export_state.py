"""Keep export UI records consistent with durable job terminal states."""

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .models import GenerationJobModel, MaterialExportModel, utcnow


async def locked_export(session: AsyncSession, job, export_id: str) -> MaterialExportModel | None:
    # Match recovery's job -> export lock order. An expired owner may not mutate
    # the replacement worker's output or failure state.
    if job.worker_id:
        owner = await session.scalar(
            select(GenerationJobModel.id)
            .where(
                GenerationJobModel.id == job.id,
                GenerationJobModel.worker_id == job.worker_id,
                GenerationJobModel.status == "running",
                GenerationJobModel.deleted_at.is_(None),
                GenerationJobModel.lease_expires_at > utcnow(),
            )
            .with_for_update()
        )
        if not owner:
            return None
    row = await session.get(MaterialExportModel, export_id, with_for_update=True)
    return row if row and row.deleted_at is None else None


async def retire_previous_material_exports(session: AsyncSession, current: MaterialExportModel) -> None:
    await session.execute(
        update(MaterialExportModel)
        .where(
            MaterialExportModel.user_id == current.user_id,
            MaterialExportModel.project_task_id == current.project_task_id,
            MaterialExportModel.export_kind == current.export_kind,
            MaterialExportModel.id != current.id,
            MaterialExportModel.deleted_at.is_(None),
            MaterialExportModel.status == "ready",
        )
        .values(deleted_at=utcnow())
    )


async def sync_export_failure(session: AsyncSession, job: GenerationJobModel) -> None:
    if job.kind not in {"export", "mv_export"} or job.status not in {"failed", "cancelled"}:
        return
    export = await session.get(MaterialExportModel, (job.request or {}).get("export_id", ""))
    if export and export.deleted_at is None and export.generation_job_id == job.id and export.user_id == job.user_id and export.status in {"queued", "running", "cancelling"}:
        if export.status == "cancelling":
            export.status, export.stage, export.error = "cancelled", "已取消", None
        else:
            export.status = "failed"
            export.stage = "导出中断，请重试"
            export.error = job.error or "导出任务已中断，请重新导出"
        export.finished_at = job.finished_at or utcnow()


async def reconcile_export_failures(session: AsyncSession, kinds: tuple[str, ...]) -> None:
    export_kinds = set(kinds) & {"export", "mv_export"}
    if not export_kinds:
        return
    rows = await session.execute(
        select(GenerationJobModel)
        .join(MaterialExportModel, MaterialExportModel.generation_job_id == GenerationJobModel.id)
        .where(
            GenerationJobModel.kind.in_(export_kinds),
            GenerationJobModel.status.in_(("failed", "cancelled")),
            GenerationJobModel.deleted_at.is_(None),
            MaterialExportModel.deleted_at.is_(None),
            MaterialExportModel.status.in_(("queued", "running", "cancelling")),
        )
        .with_for_update(skip_locked=True)
    )
    for job in rows.scalars():
        await sync_export_failure(session, job)
