from __future__ import annotations

from app.database import session_factory
from app.export_state import locked_export, retire_previous_material_exports
from app.jobs import Job
from app.material_exports.progress import _set_export_progress, export_progress_locks, export_slots
from app.material_zip import stream_material_zip
from app.models import MaterialExportModel, utcnow
from app.storage import safe_key


async def run_project_material_bundle(export_id: str, job: Job) -> dict:
    try:
        async with export_slots:
            async with session_factory() as session:
                entry = await session.get(MaterialExportModel, export_id)
                if not entry or entry.deleted_at or entry.user_id != job.user_id:
                    raise RuntimeError("主项目素材包不存在")
                if entry.status == "ready":
                    return {"exportId": export_id, "archiveUrl": entry.archive_url, "archiveSize": entry.archive_size}
                members = entry.input_snapshot["members"]

            async def progress(count: int, size: int) -> None:
                await _set_export_progress(export_id, job, 5 + 80 * count // len(members), "正在打包子项目素材", processed_assets=count, processed_bytes=size)

            async def finishing(size: int, _: int) -> None:
                await _set_export_progress(export_id, job, 95, "正在保存主项目素材包", archive_size=size)

            await _set_export_progress(export_id, job, 5, "正在打包子项目素材", total_assets=len(members))
            archive_url, archive_size = await stream_material_zip(
                safe_key(f"users/{job.user_id}/exports/projects/{job.project_id}", f"{export_id}.zip"),
                members,
                None,
                progress,
                finishing,
            )
            async with session_factory() as session:
                entry = await locked_export(session, job, export_id)
                if not entry or entry.deleted_at or entry.status not in {"queued", "running"}:
                    raise RuntimeError("导出任务已结束")
                entry.status, entry.stage, entry.progress = "ready", "导出完成", 100
                entry.archive_url, entry.archive_size, entry.finished_at = archive_url, archive_size, utcnow()
                await retire_previous_material_exports(session, entry)
                await session.commit()
            return {"exportId": export_id, "archiveUrl": archive_url, "archiveSize": archive_size}
    except Exception as exc:
        async with session_factory() as session:
            entry = await locked_export(session, job, export_id)
            if entry and not entry.deleted_at and entry.status in {"queued", "running"}:
                entry.status, entry.stage, entry.error = "failed", "打包失败", str(exc)
                entry.finished_at = utcnow()
                await session.commit()
        raise
    finally:
        export_progress_locks.pop(export_id, None)
