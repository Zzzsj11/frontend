from __future__ import annotations

from datetime import timedelta

from sqlalchemy import or_, select

from .config import settings
from .database import session_factory
from .models import GenerationJobModel, ProjectTaskModel, utcnow
from .storyboards.status import _refresh_storyboard_status_for_task
from .worker_claims import _reject_unsupported_media_job

REPLAYABLE_INTERNAL_KINDS = {"ass_outline", "general_outline", "ass_segment_retry", "storyboard_line", "billing_reconcile", "prompt_optimization", "export", "mv_export"}


MAX_INTERNAL_ATTEMPTS = 3


async def _recover_stale(kinds: tuple[str, ...], providers: tuple[str, ...], queue: str = "") -> tuple[int, int]:
    """只恢复租约已过期的任务；旧数据回退到 updated_at 判定。"""
    resumed = failed = 0
    failed_storyboard_tasks = set()
    threshold = utcnow() - timedelta(seconds=settings.worker_stale_seconds)
    async with session_factory() as session:
        from .export_state import reconcile_export_failures
        from .worker_queues import queue_conditions

        await reconcile_export_failures(session, kinds)
        rows = list(
            (
                await session.execute(
                    select(GenerationJobModel)
                    .where(
                        *queue_conditions(kinds, providers, queue),
                        GenerationJobModel.status == "running",
                        or_(
                            GenerationJobModel.lease_expires_at < utcnow(),
                            GenerationJobModel.lease_expires_at.is_(None) & (GenerationJobModel.updated_at < threshold),
                        ),
                        or_(GenerationJobModel.deleted_at.is_(None), GenerationJobModel.kind.in_(("image", "video"))),
                    )
                    .limit(1000)
                    .with_for_update(skip_locked=True)
                )
            ).scalars()
        )
        for model in rows:
            if _reject_unsupported_media_job(model):
                failed += 1
                continue
            provider = str((model.request or {}).get("_provider") or "internal")
            if providers and provider not in providers:
                continue
            if model.kind in {"export", "mv_export"}:
                from .models import MaterialExportModel

                delivered = await session.get(MaterialExportModel, (model.request or {}).get("export_id", ""), with_for_update=True)
                if model.kind == "export" and model.phase == "cancelling":
                    from .export_state import sync_export_failure

                    model.status, model.phase, model.finished_at = "cancelled", "cancelled", utcnow()
                    model.worker_id = model.heartbeat_at = model.lease_expires_at = None
                    await sync_export_failure(session, model)
                    continue
                if delivered and delivered.deleted_at is None and delivered.generation_job_id == model.id and delivered.status == "ready":
                    model.status, model.phase, model.progress = "succeeded", "succeeded", 100
                    model.result = {"exportId": delivered.id, "archiveUrl": delivered.archive_url, "archiveSize": delivered.archive_size}
                    model.finished_at = delivered.finished_at or utcnow()
                    model.worker_id = model.heartbeat_at = model.lease_expires_at = None
                    continue
            if model.deleted_at is not None and not model.provider_task_id:
                model.status = "cancelled"
                model.phase = "manual_review" if model.phase == "submitting_provider" else "cancelled"
                model.finished_at = utcnow()
                failed += 1
            elif model.kind in REPLAYABLE_INTERNAL_KINDS and model.attempt < MAX_INTERNAL_ATTEMPTS:
                model.status = "queued"
                model.phase = "queued"
                model.started_at = None
                model.attempt += 1
                if model.kind in {"export", "mv_export"}:
                    from .models import MaterialExportModel

                    export = await session.get(MaterialExportModel, (model.request or {}).get("export_id", ""))
                    if export and export.deleted_at is None and export.status != "ready":
                        export.status, export.stage = "queued", "任务中断，正在自动恢复"
                resumed += 1
            elif model.provider_task_id:
                model.status = "queued"
                model.phase = "provider_running"
                resumed += 1
            elif (
                (model.phase == "submitting_provider" and model.idempotency_key or model.kind == "video" and model.phase in {"claimed", "executing"} and provider == "all-in-one")
                and model.attempt < MAX_INTERNAL_ATTEMPTS
                and provider == "all-in-one"
                and model.kind in {"image", "video"}
            ):
                # Only replay suppliers with proven idempotent creation. ToAPIs
                # supports business-ID lookup, but does not promise deduplication.
                model.status = "queued"
                model.phase = "queued"
                if model.kind != "video":
                    model.started_at = None
                model.attempt += 1
                resumed += 1
            else:
                model.status = "failed"
                model.phase = "manual_review" if model.phase == "submitting_provider" else "failed"
                model.error = (
                    "Worker中断且重试次数已耗尽，请重新提交"
                    if model.kind in REPLAYABLE_INTERNAL_KINDS
                    else "Worker在供应商提交窗口中断；当前供应商不支持幂等创建，已停止自动重提，请先人工核对供应商任务"
                    if model.phase == "manual_review"
                    else "Worker中断且供应商任务ID尚未落库，请重新提交"
                )
                model.finished_at = utcnow()
                if model.kind == "chat" and (model.request or {}).get("session_id"):
                    from .models import ChatSessionModel

                    chat_id = model.request["session_id"]
                    chat = await session.get(ChatSessionModel, chat_id, with_for_update=True)
                    if chat and chat.user_id == model.user_id and chat.status == "running":
                        newer = await session.scalar(
                            select(GenerationJobModel.id)
                            .where(
                                GenerationJobModel.kind == "chat",
                                GenerationJobModel.user_id == model.user_id,
                                GenerationJobModel.request["session_id"].as_string() == chat_id,
                                GenerationJobModel.created_at > model.created_at,
                                GenerationJobModel.status.in_(("queued", "running")),
                                GenerationJobModel.deleted_at.is_(None),
                            )
                            .limit(1)
                        )
                        if not newer:
                            chat.status = "idle"
                elif model.kind == "storyboard_line" and model.storyboard_line_id:
                    from .models import StoryboardLineModel

                    line = await session.get(StoryboardLineModel, model.storyboard_line_id)
                    if line and line.deleted_at is None:
                        line.generation_status = "failed"
                        line.generation_error = model.error
                        failed_storyboard_tasks.add(line.project_task_id)
                elif model.kind in {"export", "mv_export"}:
                    from .models import MaterialExportModel

                    export = await session.get(MaterialExportModel, (model.request or {}).get("export_id", ""))
                    if export and export.deleted_at is None and export.status != "ready":
                        export.status, export.stage, export.error = "failed", "合成中断，请重试", model.error
                        export.finished_at = utcnow()
                elif model.kind == "prompt_optimization":
                    from .models import PromptOptimizationTaskModel

                    optimization_id = str((model.request or {}).get("optimization_task_id") or "")
                    optimization = await session.get(PromptOptimizationTaskModel, optimization_id) if optimization_id else None
                    if optimization and optimization.deleted_at is None:
                        optimization.status = "failed"
                        optimization.error = model.error
                elif model.kind in REPLAYABLE_INTERNAL_KINDS and model.project_task_id:
                    task = await session.get(ProjectTaskModel, model.project_task_id)
                    if task and task.deleted_at is None:
                        config = dict(task.storyboard_config or {})
                        progress = dict(config.get("outlineProgress") or {})
                        progress.update(error=model.error, jobId=model.id)
                        if model.kind == "ass_segment_retry":
                            progress["phase"] = "segment_retry_failed"
                        else:
                            progress["phase"] = "error"
                            task.status = "outline_failed"
                        config["outlineProgress"] = progress
                        task.storyboard_config = config
                failed += 1
            model.worker_id = None
            model.heartbeat_at = None
            model.lease_expires_at = None
        await session.commit()
    # Refresh after releasing the job locks, just as on normal prompt completion.
    for task_id in failed_storyboard_tasks:
        await _refresh_storyboard_status_for_task(task_id)
    return resumed, failed
