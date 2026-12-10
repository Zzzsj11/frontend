from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_attribution import require_generation_attribution
from app.api.media_admission import generation_context, validate_platform_references
from app.auth import CurrentUser
from app.balance import ensure_video_batch_balance
from app.config import settings
from app.database import database_session
from app.jobs import Job, automatic_reconciliation, jobs, needs_provider_reconciliation, unverified_video_failure
from app.media_providers.errors import ProviderError
from app.media_providers.generation import generate_video
from app.media_providers.kling import kling_image_inputs
from app.model_access import active_models, require_active_model
from app.models import DigitalHumanModel, GenerationJobModel, ProjectTaskModel, StoryboardLineModel, UserModel
from app.schemas import VideoGenerationBatchCreate, VideoGenerationCreate
from app.task_video_model import lock_video_task
from app.usage_quota import reserve_video_admission
from app.video_requests import compile_video_snapshot, validate_h3_mode_inputs, validate_video_references

router = APIRouter()


async def _visible_identity_urls(db: AsyncSession, image_urls, user_id: str) -> set[str]:
    if not image_urls:
        return set()
    rows = await db.execute(
        select(DigitalHumanModel.avatar_url, DigitalHumanModel.avatar_thumbnail_url).where(
            DigitalHumanModel.deleted_at.is_(None),
            or_(DigitalHumanModel.scope == "system", DigitalHumanModel.user_id == user_id),
            or_(DigitalHumanModel.avatar_url.in_(image_urls), DigitalHumanModel.avatar_thumbnail_url.in_(image_urls)),
        )
    )
    return {url for row in rows for url in row if url}


async def _identity_reference_indices(db: AsyncSession, image_urls: list[str], *, user_id: str) -> set[int]:
    known = await _visible_identity_urls(db, image_urls, user_id)
    return {index for index, url in enumerate(image_urls, 1) if url in known}


@dataclass
class VideoBatchLookups:
    items: list[VideoGenerationCreate]
    catalogs: dict = field(default_factory=dict)
    models: dict | None = None
    identities: set[str] = field(default_factory=set)
    preference: dict = field(default_factory=dict)

    async def load(self, db, user_id):
        if self.models is not None:
            return
        from ..generation_preferences import read_selection

        self.preference = await read_selection(db, user_id, "video")
        codes = {item.model for item in self.items if item.model}
        codes.add(self.preference.get("model") or settings.video_model)
        codes.add(settings.video_model)
        self.models = await active_models(db, codes, "video", snapshot_only=True)
        urls = {url for item in self.items for url in item.image_urls}
        self.identities = await _visible_identity_urls(db, urls, user_id)


async def _resolve_asset_avatar_urls(db: AsyncSession, image_urls: list[str], *, user_id: str | None = None) -> list[str]:
    """把人物 TOS 原图替换为英合供应商账号下的 asset://。"""
    if not image_urls:
        return image_urls
    rows = await db.execute(
        select(DigitalHumanModel.avatar_url, DigitalHumanModel.avatar_thumbnail_url, DigitalHumanModel.asset_avatar_url).where(
            DigitalHumanModel.deleted_at.is_(None),
            or_(DigitalHumanModel.scope == "system", DigitalHumanModel.user_id == user_id) if user_id else True,
            DigitalHumanModel.asset_avatar_url.isnot(None),
            DigitalHumanModel.asset_avatar_url != "",
            or_(DigitalHumanModel.avatar_url.in_(image_urls), DigitalHumanModel.avatar_thumbnail_url.in_(image_urls)),
        )
    )
    lookup = {url: asset for original, thumbnail, asset in rows for url in (original, thumbnail) if url}
    return [lookup.get(url, url) for url in image_urls]


@router.post("/api/generations/videos", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def create_video_generation(payload: VideoGenerationCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    job = await _enqueue_video_generation(payload, user, db)
    if not getattr(job, "reused", False):
        await reserve_video_admission(db, user.id, already_enqueued=True)
    await db.commit()
    if not getattr(job, "reused", False):
        await jobs.dispatch(job, lambda item: generate_video(payload, item))
    return job.public()


@router.post("/api/generations/videos/{job_id}/retry", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def retry_video_creation(
    job_id: str,
    user: CurrentUser,
    request_id: Annotated[str, Query(min_length=1, max_length=160)],
    db: AsyncSession = Depends(database_session),
) -> dict:
    source = await db.scalar(
        select(GenerationJobModel).where(
            GenerationJobModel.id == job_id,
            GenerationJobModel.user_id == user.id,
            GenerationJobModel.kind == "video",
            GenerationJobModel.deleted_at.is_(None),
        )
    )
    if source is None:
        raise HTTPException(404, "生成任务不存在")
    snapshot = source.request or {}
    if (
        source.status != "failed"
        or needs_provider_reconciliation(source)
        or source.provider_task_id
        or (snapshot.get("_providerSubmissionResponse") or {}).get("videoCreateOutcome") != "failed"
    ):
        raise HTTPException(409, "原工单不可重新提交")
    inputs = snapshot.get("_submissionInput")
    if not isinstance(inputs, dict) or not inputs.get("model"):
        raise HTTPException(409, "原工单缺少生成参数")
    try:
        payload = VideoGenerationCreate.model_validate({**inputs, "request_id": request_id})
    except ValidationError as exc:
        raise HTTPException(409, "原工单生成参数已不可用") from exc
    job = await _enqueue_video_generation(payload, user, db, preserve_selection=True)
    if not getattr(job, "reused", False):
        await reserve_video_admission(db, user.id, already_enqueued=True)
    await db.commit()
    if not getattr(job, "reused", False):
        await jobs.dispatch(job, lambda item: generate_video(payload, item))
    return job.public()


async def _enqueue_video_generation(
    payload: VideoGenerationCreate, user: UserModel, db: AsyncSession, *, batch: VideoBatchLookups | None = None, preserve_selection: bool = False
) -> Job:
    from ..generation_preferences import apply_media_preference, read_selection

    original_input = payload.model_dump(mode="json", exclude={"request_id"})
    if not payload.require_requested_route:
        original_input.pop("require_requested_route", None)
    if batch is None:
        await db.scalar(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    if payload.use_saved_shot_model and not (payload.storyboard_line_id and payload.project_task_id and payload.model):
        raise HTTPException(422, "按原分镜模型生成需要指定子项目、分镜和原模型")
    project_id, task_id, line_id = await generation_context(user, payload.project_task_id, payload.storyboard_line_id, db, lock_selection=payload.use_saved_shot_model)
    # 重放原请求不读取新偏好，也不要求原模型/渠道仍可用于新生成。
    if payload.request_id:
        existing = await db.scalar(
            select(GenerationJobModel)
            .where(
                GenerationJobModel.user_id == user.id,
                GenerationJobModel.kind == "video",
                GenerationJobModel.storyboard_line_id == line_id,
                GenerationJobModel.deleted_at.is_(None),
                GenerationJobModel.request["request_id"].as_string() == payload.request_id,
            )
            .order_by(GenerationJobModel.created_at.desc())
            .limit(1)
        )
        if existing:
            snapshot = existing.request or {}
            previous_input = snapshot.get("_originalSubmissionInput") or snapshot.get("_submissionInput")
            if previous_input != original_input:
                raise HTTPException(409, "同一请求标识的参数不能更改，请核对原任务")
            reused = jobs._from_model(existing)
            reused.reused = True
            return reused
    # Only fresh work needs today's account preference, active models and reference identities.
    if batch is not None:
        await batch.load(db, user.id)
    models = batch.models if batch else None
    catalogs = batch.catalogs if batch else None
    preferred_video = batch.preference if batch else await read_selection(db, user.id, "video")
    if payload.model:
        await require_active_model(db, payload.model, "video", models=models)
    if task_id:
        await lock_video_task(db, task_id)
    task = await db.get(ProjectTaskModel, task_id) if task_id else None
    line = await db.get(StoryboardLineModel, line_id) if line_id else None
    if task:
        await db.refresh(task)
    if line:
        await db.refresh(line)
    if preserve_selection:
        await apply_media_preference(db, user.id, "video", payload, preserve_selection=True, models=models)
    elif payload.use_saved_shot_model:
        from ..generation_preferences import apply_saved_shot_selection

        await apply_saved_shot_selection(db, user.id, payload, line.shot_options or {}, task.storyboard_config or {}, catalogs=catalogs, models=models)
    else:
        await apply_media_preference(db, user.id, "video", payload, catalogs=catalogs, selection=preferred_video, models=models)
    model, provider = await require_active_model(db, payload.model or settings.video_model, "video", models=models)
    if payload.mock and (not settings.mock_video_enabled or provider.code != "all-in-one"):
        raise HTTPException(422, "模拟视频仅支持测试环境的 All-in-One 模型")
    line_model = (line.shot_options or {}).get("videoModel") if line else None
    if (
        not preserve_selection
        and not payload.use_saved_shot_model
        and task
        and (task.storyboard_config or {}).get("videoModelRevision")
        and line
        and (not preferred_video or preferred_video.get("model") == line_model)
        and original_input.get("model") != line_model
    ):
        raise HTTPException(409, "该分镜的视频模型已更新，请刷新页面后再生成")
    await validate_platform_references(db, user.id, [*payload.image_urls, *payload.video_urls, *payload.audio_urls])
    if batch is None:
        identity_indices = await _identity_reference_indices(db, payload.image_urls, user_id=user.id)
    else:
        identity_indices = {index for index, url in enumerate(payload.image_urls, 1) if url in batch.identities}
    if provider.code == "all-in-one" and model.provider_model_id == "seedance-2.0":
        if "person_asset_mode" not in payload.model_fields_set and identity_indices:
            payload.person_asset_mode = True
            payload.person_reference_indices = sorted(identity_indices)
    elif payload.person_asset_mode:
        raise HTTPException(422, "人物资产模式仅支持 all in one SD2.0")
    submission_input = payload.model_dump(mode="json", exclude={"request_id"})
    if not payload.require_requested_route:
        submission_input.pop("require_requested_route", None)
    submission_input["model"] = model.code
    if line_id:
        candidates = (
            await db.scalars(
                select(GenerationJobModel)
                .where(
                    GenerationJobModel.user_id == user.id,
                    GenerationJobModel.storyboard_line_id == line_id,
                    GenerationJobModel.kind == "video",
                    GenerationJobModel.deleted_at.is_(None),
                    or_(
                        GenerationJobModel.status.in_(("queued", "running")),
                        unverified_video_failure(),
                        GenerationJobModel.phase.in_(("manual_review", "auto_reconciling")),
                        (GenerationJobModel.status == "failed") & GenerationJobModel.provider_task_id.isnot(None) & GenerationJobModel.error.contains("核查原任务"),
                        GenerationJobModel.request["request_id"].as_string() == payload.request_id if payload.request_id else False,
                    ),
                )
                .order_by(GenerationJobModel.created_at.desc())
            )
        ).all()
        # The user/task locks above serialize concurrent submissions across API processes.
        existing = next((row for row in candidates if payload.request_id and (row.request or {}).get("request_id") == payload.request_id), None)
        if existing is None:
            existing = next((row for row in candidates if row.status in {"queued", "running"} or needs_provider_reconciliation(row)), None)
        if existing is not None:
            if automatic_reconciliation(existing):
                raise HTTPException(409, f"正在自动核对并恢复原视频，无需重新生成，不会重复扣费。工单：{existing.id}")
            if needs_provider_reconciliation(existing):
                raise HTTPException(409, f"待人工核对，不能重新生成。请联系开发人员处理。工单：{existing.id}")
            if (existing.request or {}).get("_submissionInput") != submission_input:
                raise HTTPException(409, "该镜头已有生成请求，请先核对原任务；不同参数不能覆盖或重复提交")
            reused = jobs._from_model(existing)
            reused.reused = True
            return reused
    validate_video_references(payload, dict(model.capabilities or {}))
    is_h3 = bool((model.capabilities or {}).get("h3Modes"))
    if is_h3:
        validate_h3_mode_inputs(payload)
    if (model.capabilities or {}).get("providerProtocol") == "kling-native":
        try:
            kling_image_inputs(payload, identity_reference=bool(identity_indices))
        except ProviderError as exc:
            raise HTTPException(422, str(exc)) from exc
    # 仅 Seedance 使用火山人物 asset:// 协议。HappyHorse/Wan/Kling 等英和模型
    # 仍须收到公网图片 URL，不能因为共用 provider.code 而误替换成私有资产链接。
    provider_protocol = str((model.capabilities or {}).get("providerProtocol") or "")
    if provider.code == "yinghe" and model.provider_model_id != "MiniMax-H3" and not provider_protocol:
        payload.image_urls = await _resolve_asset_avatar_urls(db, payload.image_urls, user_id=user.id)
    snapshot = compile_video_snapshot(
        payload,
        model,
        provider,
        original_input=original_input,
        submission_input=submission_input,
        identity_indices=identity_indices,
        general_character_fallback=bool(
            task and task.storyboard_type == "general" and (task.storyboard_config or {}).get("cast_selection_mode") == "none" and line and line.shot_type == "character"
        ),
    )
    job = await jobs.enqueue(
        db,
        "video",
        snapshot,
        user_id=user.id,
        project_id=project_id,
        project_task_id=task_id,
        storyboard_line_id=line_id,
    )
    return job


@router.post("/api/generations/videos/batch", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def create_video_generations_batch(
    payload: VideoGenerationBatchCreate,
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
) -> dict:
    """一次受理最多200个视频工单；每个工单仍独立持久化、计费、重试和回填素材。"""
    # Replays do not consume quota, reserve funds or dispatch the original job again.
    # Load each effective model's catalog once. Replayed jobs return before channel discovery.
    await db.scalar(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    batch = VideoBatchLookups(payload.items)
    pending = [(item, await _enqueue_video_generation(item, user, db, batch=batch)) for item in payload.items]
    new_items = [item for item, job in pending if not getattr(job, "reused", False)]
    if new_items:
        await reserve_video_admission(db, user.id, count=len(new_items), already_enqueued=True)
    try:
        estimate = await ensure_video_batch_balance(new_items) if new_items else {}
    except ValueError as exc:
        raise HTTPException(402, str(exc)) from exc
    await db.commit()
    from ..worker_queues import queue_for

    notified = set()
    dispatched = set()
    for request, job in pending:
        if not getattr(job, "reused", False) and job.id not in dispatched:
            dispatched.add(job.id)
            queue = queue_for(job.kind, job.request)
            await jobs.dispatch(job, lambda item, payload=request: generate_video(payload, item), wake=queue not in notified)
            notified.add(queue)
    jobs_output = [job.public() for _, job in pending]
    return {"count": len(jobs_output), "jobs": jobs_output, **estimate}
