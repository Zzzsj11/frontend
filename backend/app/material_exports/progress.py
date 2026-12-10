from __future__ import annotations

import asyncio

from app.config import settings
from app.database import session_factory
from app.export_state import locked_export
from app.jobs import Job, jobs
from app.models import MaterialExportModel, utcnow

export_slots = asyncio.Semaphore(settings.export_concurrency)


export_progress_locks: dict[str, asyncio.Lock] = {}


def material_export_public(item: MaterialExportModel) -> dict:
    return {
        "id": item.id,
        "taskId": item.project_task_id,
        "jobId": item.generation_job_id,
        "kind": item.export_kind,
        "metadata": item.result_metadata,
        "status": item.status,
        "progress": item.progress,
        "stage": item.stage,
        "totalAssets": item.total_assets,
        "processedAssets": item.processed_assets,
        "totalBytes": item.total_bytes,
        "processedBytes": item.processed_bytes,
        "archiveSize": item.archive_size,
        "archiveUrl": item.archive_url,
        "error": item.error,
        "createdAt": item.created_at.isoformat(),
        "updatedAt": item.updated_at.isoformat(),
    }


async def _set_export_progress(
    export_id: str,
    job: Job,
    progress: int,
    stage: str,
    **values,
) -> None:
    lock = export_progress_locks.setdefault(export_id, asyncio.Lock())
    async with lock:
        async with session_factory() as session:
            item = await locked_export(session, job, export_id)
            if not item or item.deleted_at is not None:
                raise RuntimeError("导出任务不存在")
            if item.status == "cancelling":
                raise asyncio.CancelledError()
            if item.status not in {"queued", "running"}:
                raise RuntimeError("导出任务已结束")
            progress = max(item.progress, job.progress, min(progress, 99))
            item.status = "running"
            item.progress = progress
            item.stage = stage
            if item.started_at is None:
                item.started_at = utcnow()
            for key, value in values.items():
                # 多文件并发下载的回调会乱序到达；累计量必须与百分比一样保持单调，
                # 否则管理监控和用户界面会看到已下载字节数短暂倒退。
                if key in {"processed_assets", "processed_bytes", "total_bytes", "archive_size"} and value is not None:
                    setattr(item, key, max(getattr(item, key) or 0, value))
                else:
                    setattr(item, key, value)
            await session.commit()
        await jobs.update_progress(job, progress)
