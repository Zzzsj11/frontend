from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_attribution import require_generation_attribution
from app.auth import CurrentUser
from app.config import settings
from app.database import database_session
from app.kling import ASPECT_RATIOS as KLING_ASPECT_RATIOS
from app.kling import IMAGE_TYPES as KLING_IMAGE_TYPES
from app.kling import MAX_DURATION as KLING_MAX_DURATION
from app.kling import MIN_DURATION as KLING_MIN_DURATION
from app.kling import MODES as KLING_MODES
from app.kling import KlingError
from app.kling import query_task as kling_query_task
from app.rbac import require_super_admin

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _kling_guard() -> None:
    if not settings.kling_api_key:
        raise HTTPException(503, "Kling API Key 未配置，请设置 KLING_API_KEY（或 VIDEO_API_KEY/共享 AIGC_TOKEN）后重启后端")


def _kling_error(exc: KlingError) -> HTTPException:
    return HTTPException(502, str(exc))


@router.get("/kling/status")
async def kling_status(user: CurrentUser):
    """测试页初始化信息：key 是否已配置（只回显尾号）、模型与可选参数。"""
    require_super_admin(user)
    key = settings.kling_api_key
    return {
        "configured": bool(key),
        "keyTail": f"...{key[-4:]}" if len(key) >= 4 else "",
        "baseUrl": settings.kling_api_base_url,
        "model": settings.kling_model,
        "modes": list(KLING_MODES),
        "aspectRatios": list(KLING_ASPECT_RATIOS),
        "imageTypes": list(KLING_IMAGE_TYPES),
        "durationRange": [KLING_MIN_DURATION, KLING_MAX_DURATION],
    }


class KlingImageIn(BaseModel):
    image_url: str = Field(min_length=1, alias="imageUrl")
    type: str = "reference"

    model_config = {"populate_by_name": True}


class KlingVideoIn(BaseModel):
    video_url: str = Field(min_length=1, alias="videoUrl")
    refer_type: str | None = Field(default=None, alias="referType")
    keep_original_sound: str | None = Field(default=None, alias="keepOriginalSound")

    model_config = {"populate_by_name": True}


class KlingTaskIn(BaseModel):
    prompt: str = Field(default="", max_length=8000)
    negative_prompt: str = Field(default="", max_length=2000, alias="negativePrompt")
    images: list[KlingImageIn] = Field(default_factory=list, max_length=4)
    videos: list[KlingVideoIn] = Field(default_factory=list, max_length=2)
    element_ids: list[str] = Field(default_factory=list, max_length=4, alias="elementIds")
    duration: float = Field(default=5, ge=KLING_MIN_DURATION, le=KLING_MAX_DURATION)
    mode: str = "pro"
    aspect_ratio: str = Field(default="16:9", alias="aspectRatio")
    sound: str = "off"
    cfg_scale: float = Field(default=0.5, ge=0, le=1, alias="cfgScale")

    model_config = {"populate_by_name": True}


@router.post("/kling/tasks", status_code=201, dependencies=[Depends(require_generation_attribution)])
async def kling_task_create(payload: KlingTaskIn, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    raise HTTPException(410, "该视频渠道已退役，请使用 all in one 视频模型")


@router.get("/kling/tasks/{task_id}")
async def kling_task_query(task_id: str, user: CurrentUser):
    """查询任务状态，透传 task_status/task_result/task_status_msg。"""
    require_super_admin(user)
    _kling_guard()
    try:
        return await kling_query_task(task_id)
    except KlingError as exc:
        raise _kling_error(exc) from exc
