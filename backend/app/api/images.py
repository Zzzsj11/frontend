from __future__ import annotations

import base64
import binascii
import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_attribution import require_generation_attribution
from app.api.media_admission import _check_concurrency, generation_context, validate_platform_references
from app.auth import CurrentUser
from app.config import settings
from app.database import database_session
from app.image_model_policy import validate_image_selection
from app.jobs import jobs, needs_provider_reconciliation
from app.media_providers.generation import generate_image
from app.model_access import require_active_model
from app.models import GenerationJobModel, UserModel
from app.prompts import get_prompt
from app.schemas import ImageGenerationCreate, PortraitPromptParams
from app.storage import MAX_IMAGE_BYTES, put_image_with_thumbnail, safe_key
from app.usage_quota import consume_daily_quota
from app.video_requests import generation_request_snapshot

router = APIRouter()


async def store_inline_reference(reference: str, user_id: str) -> str:
    if not reference.startswith("data:"):
        return reference
    try:
        header, data = reference.split(",", 1)
        mime_type = header.removeprefix("data:").removesuffix(";base64")
        if header != f"data:{mime_type};base64" or mime_type not in {"image/png", "image/jpeg", "image/webp"} or len(data) > 4 * (MAX_IMAGE_BYTES // 3 + 1):
            raise ValueError("不支持的内联图片")
        content = base64.b64decode(data, validate=True)
        key = safe_key(f"users/{user_id}/references", "image." + mime_type.split("/")[-1])
        url, _ = await put_image_with_thumbnail(key, content, mime_type)
        return url
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(422, "内联参考图片无法解析") from exc


async def _portrait_prompt(description: str, style: str) -> str:
    """数字人定妆照提示词：模板在提示词注册中心（portrait.digital_human_ref），描述/风格的条件拼接逻辑留在代码。"""
    parts = []
    if description.strip():
        parts.append(f"角色描述：{description.strip()}")
    # style 是资产分类（如“男/女/古风”），仅为兼容旧客户端保留参数，不能作为画面要求。
    extra = "。".join(parts) + "。" if parts else ""
    return (await get_prompt("portrait.digital_human_ref")).render(extra=extra)


@router.post("/api/generations/images/portrait-prompt")
async def preview_portrait_prompt(payload: PortraitPromptParams, user: CurrentUser) -> dict:
    """按当前注册中心模板拼装定妆照提示词（不调模型、不落库）；前端用于草稿恢复与重生兜底。"""
    return {"prompt": await _portrait_prompt(payload.description, payload.style)}


def _scene_image_digest(payload: ImageGenerationCreate) -> str:
    values = payload.model_dump(exclude={"project_task_id", "storyboard_line_id"})
    values["images"] = [hashlib.sha256(ref.encode()).hexdigest() for ref in payload.images]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@router.post("/api/generations/images", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def create_image_generation(payload: ImageGenerationCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    from ..generation_preferences import apply_media_preference

    if payload.model:
        await require_active_model(db, payload.model, "image")
    await apply_media_preference(db, user.id, "image", payload)
    if payload.portrait is not None:
        payload.prompt = await _portrait_prompt(payload.portrait.description, payload.portrait.style)
    if not payload.prompt.strip():
        raise HTTPException(422, "prompt 与 portrait 至少提供其一")
    # 人物身份卡与场景图默认使用 all in one Nano Banana，并固化实际模型供 Worker 和用量对账。
    if not payload.model and (payload.portrait is not None or payload.purpose == "digital_human"):
        payload.model = settings.digital_human_image_model
    model, provider = await require_active_model(db, payload.model or settings.image_model, "image")
    payload.model = model.code
    validate_image_selection(
        model.code,
        model.capabilities or {},
        size=payload.size,
        resolution=payload.resolution,
        purpose=payload.purpose,
        images=payload.images,
        quality=payload.quality,
    )
    await validate_platform_references(db, user.id, payload.images)
    project_id, task_id, line_id = await generation_context(user, payload.project_task_id, payload.storyboard_line_id, db)
    digest = None
    if line_id and payload.purpose == "scene":
        digest = _scene_image_digest(payload)
        if db.get_bind().dialect.name == "postgresql":
            # Serialize this shot across API replicas, without holding the user's
            # quota lock during reference uploads.
            await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("scene-image:" + line_id, 0))))
        existing = await db.scalar(
            select(GenerationJobModel)
            .where(
                GenerationJobModel.user_id == user.id,
                GenerationJobModel.storyboard_line_id == line_id,
                GenerationJobModel.kind == "image",
                GenerationJobModel.deleted_at.is_(None),
            )
            .order_by(GenerationJobModel.created_at.desc())
            .limit(1)
        )
        if existing and (existing.status in {"queued", "running"} or needs_provider_reconciliation(existing)):
            previous = existing.request or {}
            prior_digest = previous.get("_sceneImageDigest")
            if not prior_digest:
                prior_digest = _scene_image_digest(ImageGenerationCreate.model_validate(previous))
            if digest != prior_digest:
                raise HTTPException(409, "此镜头已有不同参数的图片工单，请先等待或核对原工单")
            return jobs._from_model(existing).public()
    payload.images = [await store_inline_reference(reference, user.id) for reference in payload.images]
    await db.execute(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    await _check_concurrency(db, user.id, "image", settings.image_generation_concurrency)
    await consume_daily_quota(db, user_id=user.id, category="image", commit=False)
    job = await jobs.enqueue(
        db,
        "image",
        {**generation_request_snapshot(payload, model, provider), **({"_sceneImageDigest": digest} if digest else {})},
        user_id=user.id,
        project_id=project_id,
        project_task_id=task_id,
        storyboard_line_id=line_id,
    )
    await db.commit()
    await jobs.dispatch(job, lambda item: generate_image(payload, item))
    # 响应携带最终生效的 prompt（portrait 模式由后端拼装），供前端落库 avatarPrompt
    return {**job.public(), "prompt": payload.prompt}
