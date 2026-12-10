from __future__ import annotations

import mimetypes
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_routes.audit import audit, iso
from app.admin_routes.runninghub_lab import _runninghub_error, _runninghub_guard
from app.agent_attribution import current_agent_attribution, current_test_run_id, require_generation_attribution
from app.auth import CurrentUser
from app.config import settings
from app.database import database_session
from app.jobs import jobs as job_manager
from app.models import PromptOptimizationTaskModel
from app.prompt_optimizer import MEDIA_LIMITS as PROMPT_OPTIMIZER_MEDIA_LIMITS
from app.prompt_optimizer import PROVIDERS as PROMPT_OPTIMIZER_PROVIDERS
from app.prompt_optimizer import RATIOS as PROMPT_OPTIMIZER_RATIOS
from app.prompt_optimizer import provider_status as prompt_optimizer_provider_status
from app.rbac import require_super_admin
from app.runninghub import RunningHubError
from app.runninghub import upload_media as rh_upload_media
from app.storage import get_storage, is_user_owned_tos_url, put_image_with_thumbnail, safe_key

router = APIRouter(prefix="/api/admin", tags=["admin"])


class PromptOptimizerMediaIn(BaseModel):
    kind: str = Field(pattern="^(image|video|audio)$")
    url: str = Field(min_length=1, max_length=2000)
    name: str = Field(default="", max_length=255)
    mime_type: str = Field(default="", max_length=120, alias="mimeType")
    role: str = Field(default="reference", max_length=120)

    model_config = {"populate_by_name": True}


class PromptOptimizerRunIn(BaseModel):
    provider: str
    prompt: str = Field(min_length=1, max_length=7000)
    duration: int = Field(default=8, ge=4, le=15)
    ratio: str = Field(default="16:9")
    media: list[PromptOptimizerMediaIn] = Field(default_factory=list, max_length=15)


def _prompt_optimizer_json(item: PromptOptimizationTaskModel) -> dict[str, Any]:
    return {
        "id": item.id,
        "provider": item.provider,
        "model": item.model,
        "status": item.status,
        "inputPrompt": item.input_prompt,
        "outputPrompt": item.output_prompt,
        "duration": item.duration,
        "ratio": item.ratio,
        "media": item.input_media,
        "providerTaskId": item.provider_task_id,
        "usage": item.usage_data,
        "error": item.error,
        "createdAt": iso(item.created_at),
    }


@router.get("/prompt-optimizer/status")
async def prompt_optimizer_status(user: CurrentUser):
    require_super_admin(user)
    return {
        "providers": prompt_optimizer_provider_status(),
        "limits": {"images": 9, "videos": 3, "audios": 3, "videoSeconds": 15, "audioSeconds": 15},
        "ratios": list(PROMPT_OPTIMIZER_RATIOS),
        "durationRange": [4, 15],
    }


@router.post("/prompt-optimizer/upload")
async def prompt_optimizer_upload(file: UploadFile, user: CurrentUser):
    require_super_admin(user)
    if settings.llm_channel != "all-in-one":
        _runninghub_guard()
    content = await file.read(50 * 1024 * 1024 + 1)
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(413, "素材不能超过 50MB")
    mime_type = (file.content_type or mimetypes.guess_type(file.filename or "")[0] or "application/octet-stream").lower()
    kind = "image" if mime_type.startswith("image/") else "video" if mime_type.startswith("video/") else "audio" if mime_type.startswith("audio/") else ""
    if not kind:
        raise HTTPException(422, "仅支持图片、视频或音频素材")
    key = safe_key(f"users/{user.id}/prompt-optimizer/{kind}", file.filename or f"reference-{kind}")
    if kind == "image":
        url, thumbnail_url = await put_image_with_thumbnail(key, content, mime_type)
    else:
        url = await get_storage().put_bytes(key, content, mime_type)
        thumbnail_url = None
    runninghub = {}
    if settings.llm_channel != "all-in-one":
        try:
            runninghub = await rh_upload_media(content, file.filename or f"reference-{kind}")
        except RunningHubError as exc:
            raise _runninghub_error(exc) from exc
    return {
        "kind": kind,
        "url": url,
        "thumbnailUrl": thumbnail_url,
        "runningHubFileName": runninghub.get("fileName", ""),
        "runningHubDownloadUrl": runninghub.get("downloadUrl", ""),
        "name": file.filename or "",
        "mimeType": mime_type,
        "size": len(content),
    }


@router.get("/prompt-optimizer/tasks")
async def prompt_optimizer_tasks(user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    items = list(
        (
            await db.execute(
                select(PromptOptimizationTaskModel)
                .where(PromptOptimizationTaskModel.user_id == user.id, PromptOptimizationTaskModel.deleted_at.is_(None))
                .order_by(PromptOptimizationTaskModel.created_at.desc())
                .limit(20)
            )
        )
        .scalars()
        .all()
    )
    return {"items": [_prompt_optimizer_json(item) for item in items]}


@router.post("/prompt-optimizer/tasks", status_code=201, dependencies=[Depends(require_generation_attribution)])
async def prompt_optimizer_create(payload: PromptOptimizerRunIn, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    if payload.provider not in PROMPT_OPTIMIZER_PROVIDERS:
        raise HTTPException(422, "不支持的提示词优化服务")
    if payload.ratio not in PROMPT_OPTIMIZER_RATIOS:
        raise HTTPException(422, "不支持的画面比例")
    status = prompt_optimizer_provider_status()[payload.provider]
    if not status["configured"]:
        raise HTTPException(503, f"{payload.provider} 提示词优化密钥未配置")
    media = [item.model_dump(by_alias=True) for item in payload.media]
    counts = {kind: sum(item["kind"] == kind for item in media) for kind in PROMPT_OPTIMIZER_MEDIA_LIMITS}
    for kind, limit in PROMPT_OPTIMIZER_MEDIA_LIMITS.items():
        if counts[kind] > limit:
            raise HTTPException(422, f"{kind} 素材最多 {limit} 个")
    if not media:
        raise HTTPException(422, "请至少上传一个参考素材")
    if any(not is_user_owned_tos_url(item["url"], user.id) for item in media):
        raise HTTPException(422, "参考素材必须先通过本页上传到 TOS")
    origin, agent_name, agent_run_id = current_agent_attribution()
    item = PromptOptimizationTaskModel(
        id=f"prompt-opt-{uuid.uuid4().hex}",
        user_id=user.id,
        provider=payload.provider,
        model=status["model"],
        status="running",
        input_prompt=payload.prompt,
        duration=payload.duration,
        ratio=payload.ratio,
        input_media=media,
        generation_origin=origin,
        agent_name=agent_name,
        agent_run_id=agent_run_id,
        test_run_id=current_test_run_id(),
    )
    db.add(item)
    await db.flush()
    job = await job_manager.enqueue(
        db,
        "prompt_optimization",
        {"optimization_task_id": item.id, "_provider": payload.provider, "_operation": "admin_prompt_optimization", "_agentName": agent_name, "_agentRunId": agent_run_id},
        user_id=user.id,
    )
    await audit(db, request, user, "prompt_optimizer.create", "prompt_optimization_task", item.id, None, {"provider": item.provider, "status": item.status, "mediaCounts": counts})
    await db.commit()
    from ..creative import run_prompt_optimization_job

    await job_manager.dispatch(job, run_prompt_optimization_job)
    return _prompt_optimizer_json(item)


@router.get("/prompt-optimizer/tasks/{task_id}")
async def prompt_optimizer_query(task_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    item = (
        await db.execute(
            select(PromptOptimizationTaskModel).where(
                PromptOptimizationTaskModel.id == task_id,
                PromptOptimizationTaskModel.user_id == user.id,
                PromptOptimizationTaskModel.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if not item:
        raise HTTPException(404, "提示词优化任务不存在")
    return _prompt_optimizer_json(item)
