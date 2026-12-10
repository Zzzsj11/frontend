from __future__ import annotations

from app.config import settings
from app.database import session_factory
from app.export_state import locked_export, retire_previous_material_exports
from app.jobs import Job
from app.material_exports.legacy_archive import write_legacy_archive
from app.material_exports.manifest import archive_members, complete_portrait_sizes, load_sources
from app.material_exports.progress import _set_export_progress, export_progress_locks, export_slots
from app.material_zip import stream_material_zip
from app.models import (
    MaterialExportModel,
    ProjectModel,
    ProjectTaskModel,
    utcnow,
)
from app.storage import safe_key


async def _run_material_export(export_id: str, job: Job) -> dict:
    try:
        async with export_slots:
            async with session_factory() as session:
                export = await session.get(MaterialExportModel, export_id)
                if not export or export.deleted_at is not None:
                    raise RuntimeError("导出任务不存在")
                if export.status == "ready":
                    return {"exportId": export.id, "archiveUrl": export.archive_url, "archiveSize": export.archive_size}
                task = await session.get(ProjectTaskModel, export.project_task_id)
                if not task or task.deleted_at is not None:
                    raise RuntimeError("子项目不存在")
                project = await session.get(ProjectModel, task.project_id)
                if not project or project.deleted_at is not None or project.user_id != job.user_id or export.user_id != job.user_id:
                    raise RuntimeError("素材导出不存在")
                sources = await load_sources(session, task, project)
            await complete_portrait_sizes(sources.humans, job.user_id)
            downloads, markdown = archive_members(sources)
            total_assets = len(downloads)
            await _set_export_progress(export_id, job, 5, "正在整理视频脚本与素材", total_assets=total_assets)
            if settings.storage_backend == "oss":

                async def report_assets(count: int, size: int) -> None:
                    progress = 5 + int(80 * count / max(1, total_assets))
                    await _set_export_progress(
                        export_id,
                        job,
                        progress,
                        f"正在打包并上传 {count}/{total_assets}",
                        processed_assets=count,
                        processed_bytes=size,
                    )

                async def report_finishing(archive_bytes: int, source_bytes: int) -> None:
                    await _set_export_progress(
                        export_id,
                        job,
                        95,
                        "正在确认素材包",
                        archive_size=archive_bytes,
                        processed_assets=total_assets,
                        processed_bytes=source_bytes,
                        total_bytes=source_bytes,
                    )

                archive_url, archive_size = await stream_material_zip(
                    safe_key(f"users/{job.user_id}/exports/{job.project_task_id}", f"{export_id}-{job.attempt}.zip"),
                    downloads,
                    markdown,
                    report_assets,
                    report_finishing,
                )
            else:
                archive_url, archive_size = await write_legacy_archive(export_id, job, downloads, markdown)
            async with session_factory() as session:
                export = await locked_export(session, job, export_id)
                if not export or export.status not in {"running", "queued", "ready"}:
                    raise RuntimeError("导出任务已结束")
                if export.status == "ready":
                    return {"exportId": export.id, "archiveUrl": export.archive_url, "archiveSize": export.archive_size}
                export.status = "ready"
                export.progress = 100
                export.stage = "导出完成"
                export.archive_url = archive_url
                export.archive_size = archive_size
                export.finished_at = utcnow()
                await retire_previous_material_exports(session, export)
                await session.commit()
            return {"exportId": export_id, "archiveUrl": archive_url, "archiveSize": archive_size}
    except Exception as exc:
        async with session_factory() as session:
            export = await locked_export(session, job, export_id)
            if export and export.deleted_at is None and export.status in {"queued", "running"}:
                export.status = "failed"
                export.stage = "导出失败"
                export.error = str(exc).strip() or type(exc).__name__
                export.finished_at = utcnow()
                await session.commit()
        raise
    finally:
        export_progress_locks.pop(export_id, None)
