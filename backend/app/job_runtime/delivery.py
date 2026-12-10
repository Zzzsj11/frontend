from __future__ import annotations

import logging
import time
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.job_runtime.state import Job, JobExpiredError, _timestamp

from ..agent_attribution import attribution_context
from ..database import session_factory
from ..models import GenerationJobModel, ProjectModel, ProjectTaskModel, SceneAssetModel, ShotAssetModel, StoryboardLineModel, TokenUsageModel, utcnow
from ..token_usage import add_token_usage, normalize_usage

logger = logging.getLogger(__name__)


async def record_media_usage(session: AsyncSession, model: GenerationJobModel, usage, request_id, operation: str, provider: str, model_name: str) -> None:
    """Upsert under the generation job row lock, retaining historical request attribution."""
    record = await session.scalar(
        select(TokenUsageModel)
        .where(TokenUsageModel.generation_job_id == model.id, TokenUsageModel.request_id == request_id, TokenUsageModel.deleted_at.is_(None))
        .order_by(TokenUsageModel.created_at.desc())
        .limit(1)
    )
    if record is None and request_id:
        # Older media jobs wrote their final usage without the upstream ID.
        # Only adopt the matching final operation, never a separate failed attempt.
        record = await session.scalar(
            select(TokenUsageModel)
            .where(
                TokenUsageModel.generation_job_id == model.id, TokenUsageModel.operation == operation, TokenUsageModel.request_id.is_(None), TokenUsageModel.deleted_at.is_(None)
            )
            .order_by(TokenUsageModel.created_at.desc())
            .limit(1)
        )
        if record is not None:
            record.request_id = request_id
    if record is None:
        with attribution_context(model.generation_origin, model.agent_name, model.agent_run_id, model.test_run_id):
            record, _ = add_token_usage(
                session,
                operation=operation,
                provider=provider,
                model=model_name,
                usage=usage,
                user_id=model.user_id,
                project_id=model.project_id,
                project_task_id=model.project_task_id,
                storyboard_line_id=model.storyboard_line_id,
                generation_job_id=model.id,
                request_id=request_id,
            )
            record.id = "usage-" + uuid.uuid5(uuid.NAMESPACE_URL, f"mv/media/{model.id}/{request_id or ''}").hex
    else:
        record.operation, record.provider, record.model = operation, provider, model_name
        record.test_run_id = model.test_run_id
        record.generation_origin, record.agent_name, record.agent_run_id = model.generation_origin, model.agent_name, model.agent_run_id
        if usage is not None:
            normalized = normalize_usage(usage)
            record.input_tokens, record.output_tokens = normalized["inputTokens"], normalized["outputTokens"]
            record.cached_input_tokens, record.total_tokens = normalized["cachedInputTokens"], normalized["totalTokens"]
            record.raw_usage = normalized["raw"]


async def deliver_result(job: Job, *, provider_confirmed_recovery: bool = False) -> None:
    if not job.result:
        return
    if job.kind == "video" and job.result.get("videoUrl"):
        from ..video_metadata import probe_video_url, provider_resolution

        request = job.request or {}
        requested = str(request.get("resolution") or "720p")
        job.result["requestedResolution"] = requested
        job.result["providerResolution"] = provider_resolution(
            str(request.get("model") or ""),
            requested,
            request.get("_capabilities") if isinstance(request.get("_capabilities"), dict) else None,
        )
        if not job.video_metadata_probed:
            try:
                job.result.update(await probe_video_url(str(job.result["videoUrl"])))
            except Exception:
                logger.exception("video metadata probe failed: job_id=%s", job.id)
    async with session_factory() as session:
        model = await session.get(GenerationJobModel, job.id, with_for_update=True)
        if job.worker_id and (not model or model.worker_id != job.worker_id):
            raise JobExpiredError("工单已被其他 Worker 接管，停止写入资产和用量")
        if not model or (provider_confirmed_recovery and model.deleted_at is not None):
            raise JobExpiredError("工单已删除，停止恢复")
        if model.worker_id and model.worker_id.startswith("reconcile-") and model.worker_id != job.worker_id:
            raise JobExpiredError("原工单已由自动恢复接管")
        if model.status == "succeeded":
            job.status, job.phase, job.result, job.error = "succeeded", "succeeded", model.result, None
            return
        if provider_confirmed_recovery:
            if job.worker_id and model.lease_expires_at and _timestamp(model.lease_expires_at) <= time.time():
                raise JobExpiredError("恢复租约已失效")
            if job.worker_id and job.worker_id.startswith("reconcile-"):
                project = await session.get(ProjectModel, job.project_id) if job.project_id else None
                task = await session.get(ProjectTaskModel, job.project_task_id) if job.project_task_id else None
                if (job.project_id and (not project or project.deleted_at or project.user_id != job.user_id)) or (
                    job.project_task_id and (not task or task.deleted_at or not project or task.project_id != project.id)
                ):
                    raise JobExpiredError("项目已删除或归属已变化，停止恢复")
            line = await session.get(StoryboardLineModel, job.storyboard_line_id, with_for_update=True) if job.storyboard_line_id else None
            if job.storyboard_line_id and (not line or line.deleted_at is not None or line.project_task_id != job.project_task_id):
                raise JobExpiredError("镜头已删除，停止恢复")
        terminal = bool(not provider_confirmed_recovery and model and model.status in {"failed", "cancelled"})
        if job.kind in {"image", "video"}:
            await record_media_usage(
                session,
                model,
                job.result.get("usage"),
                job.result.get("providerTaskId"),
                f"generation_{job.kind}",
                str(job.result.get("provider") or model.provider or ""),
                str(job.result.get("model") or (job.request or {}).get("model") or ""),
            )
        if terminal:
            job.status, job.phase = model.status, model.phase
            job.error = model.error if model else job.error
        elif model.deleted_at is None and job.storyboard_line_id and job.kind == "image" and job.result.get("urls"):
            await session.execute(select(StoryboardLineModel.id).where(StoryboardLineModel.id == job.storyboard_line_id).with_for_update())
            newer_job = await session.scalar(
                select(GenerationJobModel.id)
                .where(
                    GenerationJobModel.storyboard_line_id == job.storyboard_line_id,
                    GenerationJobModel.kind == "image",
                    GenerationJobModel.deleted_at.is_(None),
                    GenerationJobModel.created_at > model.created_at,
                )
                .limit(1)
            )
            current = (
                (
                    await session.execute(
                        select(SceneAssetModel).where(
                            SceneAssetModel.storyboard_line_id == job.storyboard_line_id, SceneAssetModel.deleted_at.is_(None), SceneAssetModel.is_current.is_(True)
                        )
                    )
                )
                .scalars()
                .all()
            )
            if not newer_job:
                for item in current:
                    item.is_current = False
                await session.flush()
            thumbnails = job.result.get("thumbnailUrls") or []
            session.add(
                SceneAssetModel(
                    id=f"scene-{uuid.uuid4().hex}",
                    storyboard_line_id=job.storyboard_line_id,
                    generation_job_id=job.id,
                    image_url=job.result["urls"][0],
                    image_thumbnail_url=thumbnails[0] if thumbnails else None,
                    prompt=str((job.request or {}).get("prompt") or ""),
                    is_current=not newer_job,
                )
            )
        elif model.deleted_at is None and job.storyboard_line_id and job.kind == "video" and job.result.get("videoUrl"):
            await session.execute(select(StoryboardLineModel.id).where(StoryboardLineModel.id == job.storyboard_line_id).with_for_update())
            existing_asset = await session.scalar(select(ShotAssetModel).where(ShotAssetModel.generation_job_id == job.id, ShotAssetModel.deleted_at.is_(None)).limit(1))
            newer_job = await session.scalar(
                select(GenerationJobModel.id)
                .where(
                    GenerationJobModel.storyboard_line_id == job.storyboard_line_id,
                    GenerationJobModel.kind == "video",
                    GenerationJobModel.deleted_at.is_(None),
                    GenerationJobModel.created_at > model.created_at,
                )
                .limit(1)
            )
            make_current = not newer_job
            current = (
                (
                    await session.execute(
                        select(ShotAssetModel).where(
                            ShotAssetModel.storyboard_line_id == job.storyboard_line_id, ShotAssetModel.deleted_at.is_(None), ShotAssetModel.is_current.is_(True)
                        )
                    )
                )
                .scalars()
                .all()
            )
            for item in current:
                if make_current:
                    item.is_current = False
            if existing_asset and make_current:
                existing_asset.is_current = True
            request = job.request or {}
            asset_id = existing_asset.id if existing_asset else f"shot-{uuid.uuid4().hex}"
            job.result["assetId"] = asset_id
            if not existing_asset:
                session.add(
                    ShotAssetModel(
                        id=asset_id,
                        storyboard_line_id=job.storyboard_line_id,
                        generation_job_id=job.id,
                        model_code=str(request.get("model") or "") or None,
                        cover_url=job.result["coverUrl"],
                        cover_thumbnail_url=job.result.get("coverThumbnailUrl"),
                        video_url=job.result["videoUrl"],
                        duration=float(job.result.get("duration") or 0),
                        resolution=str(request.get("resolution") or "720p"),
                        requested_resolution=str(job.result.get("requestedResolution") or request.get("resolution") or "720p"),
                        provider_resolution=str(job.result.get("providerResolution") or ""),
                        actual_width=int(job.result.get("actualWidth") or 0) or None,
                        actual_height=int(job.result.get("actualHeight") or 0) or None,
                        fps=float(job.result.get("fps") or 0) or None,
                        codec=str(job.result.get("codec") or ""),
                        actual_duration=float(job.result.get("actualDuration") or 0) or None,
                        file_size=int(job.result.get("fileSize") or 0) or None,
                        ratio=str(job.result.get("ratio") or request.get("ratio") or "16:9"),
                        prompt=str(request.get("prompt") or ""),
                        is_current=make_current,
                    )
                )
        if not terminal and job.kind in {"image", "video"}:
            # Asset, usage and terminal state commit together; retries cannot duplicate them.
            model.status, model.phase, model.progress = "succeeded", "succeeded", 100
            model.result, model.error, model.finished_at = job.result, None, utcnow()
            if provider_confirmed_recovery:
                model.worker_id, model.lease_expires_at, model.reconciliation_next_at = None, None, None
            from ..video_billing import reconcile_video_job

            await session.flush()
            if provider_confirmed_recovery and job.kind == "video":
                await reconcile_video_job(session, model)
        await session.commit()
