from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_routes.audit import iso
from app.agent_attribution import require_generation_attribution
from app.auth import CurrentUser
from app.config import settings
from app.database import database_session
from app.models import DigitalHumanModel, H3TestPresetModel, ProjectCastModel, ProjectModel, ProjectTaskModel, ShotAssetModel, StoryboardLineModel, UserModel
from app.rbac import require_super_admin
from app.runninghub import (
    ASPECT_RATIOS,
    DEFAULT_FIRST_FRAME_MEGAPIXELS,
    DEFAULT_STAGE1_MEGAPIXELS,
    DEFAULT_STAGE2_MEGAPIXELS,
    DEFAULT_TEXT_MEGAPIXELS,
    FIRST_FRAME_ASPECT_RATIOS,
    MAX_DURATION,
    MEGAPIXELS_MAX,
    MEGAPIXELS_MIN,
    MEGAPIXELS_PRESETS_16X9,
    MIN_DURATION,
    TEXT_ASPECT_RATIOS,
    RunningHubError,
)
from app.runninghub import query_task as rh_query_task
from app.runninghub import upload_media as rh_upload_media
from app.storage import get_storage, import_remote, safe_key

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _runninghub_guard() -> None:
    if not settings.runninghub_api_key:
        raise HTTPException(503, "RunningHub API Key 未配置，请在 backend/.env 设置 RUNNINGHUB_API_KEY 后重启后端")


def _runninghub_error(exc: RunningHubError) -> HTTPException:
    return HTTPException(502, str(exc))


def _h3_preset_json(item: H3TestPresetModel) -> dict[str, Any]:
    return {
        "id": item.id,
        "name": item.name,
        "mode": item.mode,
        "comparisonMode": (item.usage_data or {}).get("comparisonMode", item.mode),
        "prompt": item.prompt,
        "duration": item.duration,
        "aspectRatio": item.aspect_ratio,
        "inputMedia": item.input_media,
        "outputMedia": item.output_media,
        "taskId": item.task_id,
        "taskStatus": item.task_status,
        "usage": item.usage_data,
        "createdAt": iso(item.created_at),
    }


def _h3_first_frame_ratio(ratio: str) -> str:
    return {
        "16:9": "16:9 (Widescreen)",
        "9:16": "9:16 (Portrait Widescreen)",
        "1:1": "1:1 (Square)",
        "4:3": "4:3 (Classic)",
        "3:4": "3:4 (Portrait Standard)",
    }.get(ratio, "16:9 (Widescreen)")


@router.get("/runninghub/presets")
async def runninghub_presets(user: CurrentUser, db: AsyncSession = Depends(database_session)):
    """读取当前管理员自己的持久化 H3 测试输入和 TOS 输出。"""
    require_super_admin(user)
    rows = (
        await db.execute(
            select(H3TestPresetModel)
            .where(H3TestPresetModel.user_id == user.id, H3TestPresetModel.deleted_at.is_(None))
            .order_by(H3TestPresetModel.sort_order, H3TestPresetModel.created_at.desc())
        )
    ).scalars()
    return {"items": [_h3_preset_json(item) for item in rows]}


@router.get("/runninghub/status")
async def runninghub_status(user: CurrentUser):
    """测试页初始化信息：key 是否已配置（只回显尾号）、工作流 ID、可选参数。"""
    require_super_admin(user)
    key = settings.runninghub_api_key
    return {
        "configured": bool(key),
        "keyTail": f"...{key[-4:]}" if len(key) >= 4 else "",
        "workflowId": settings.runninghub_workflow_id,
        "modes": ["reference", "text", "first_frame", "first_last"],
        "aspectRatios": list(ASPECT_RATIOS),
        "firstFrameAspectRatios": list(FIRST_FRAME_ASPECT_RATIOS),
        "textAspectRatios": list(TEXT_ASPECT_RATIOS),
        "durationRange": [MIN_DURATION, MAX_DURATION],
        # 一/二阶段共用同一张 megapixels → 16:9 分辨率表
        "megapixelsPresets": [{"value": value, "size": size} for value, size in MEGAPIXELS_PRESETS_16X9],
        "megapixelsDefault": [DEFAULT_STAGE1_MEGAPIXELS, DEFAULT_STAGE2_MEGAPIXELS],
        "textMegapixelsDefault": DEFAULT_TEXT_MEGAPIXELS,
        "firstFrameMegapixelsDefault": DEFAULT_FIRST_FRAME_MEGAPIXELS,
    }


@router.get("/runninghub/comparison-sources")
async def runninghub_comparison_sources(user: CurrentUser, db: AsyncSession = Depends(database_session)):
    """列出所有用户已生成 Seedance 2.0 成片且具备公网首帧的通用分镜镜头。"""
    require_super_admin(user)
    rows = (
        await db.execute(
            select(UserModel, ProjectModel, ProjectTaskModel, StoryboardLineModel, ShotAssetModel, DigitalHumanModel)
            .join(ProjectModel, ProjectModel.user_id == UserModel.id)
            .join(ProjectTaskModel, ProjectTaskModel.project_id == ProjectModel.id)
            .join(StoryboardLineModel, StoryboardLineModel.project_task_id == ProjectTaskModel.id)
            .join(ShotAssetModel, ShotAssetModel.storyboard_line_id == StoryboardLineModel.id)
            .join(ProjectCastModel, ProjectCastModel.project_task_id == ProjectTaskModel.id, isouter=True)
            .join(DigitalHumanModel, DigitalHumanModel.id == ProjectCastModel.digital_human_id, isouter=True)
            .where(
                UserModel.deleted_at.is_(None),
                ProjectModel.deleted_at.is_(None),
                ProjectTaskModel.deleted_at.is_(None),
                ProjectTaskModel.storyboard_type == "general",
                StoryboardLineModel.deleted_at.is_(None),
                ShotAssetModel.deleted_at.is_(None),
                ShotAssetModel.is_current.is_(True),
                ShotAssetModel.cover_url != "",
                ShotAssetModel.video_url != "",
            )
            .order_by(UserModel.username, ProjectTaskModel.created_at.desc(), StoryboardLineModel.sort_order, StoryboardLineModel.id)
            .limit(500)
        )
    ).all()
    items = []
    seen: set[str] = set()
    for owner, project, task, line, asset, human in rows:
        if line.id in seen or (line.shot_options or {}).get("videoModel") != "doubao-seedance-2.0":
            continue
        seen.add(line.id)
        references = [
            {
                "id": f"{line.id}:seedance-cover",
                "label": "首帧",
                "url": asset.cover_url,
                "kind": "cover",
            }
        ]
        if human and human.avatar_url:
            references.append(
                {
                    "id": f"{line.id}:cast:{human.id}",
                    "label": human.name,
                    "url": human.asset_avatar_url or human.avatar_url,
                    "kind": "character",
                }
            )
        items.append(
            {
                "lineId": line.id,
                "lineOrder": line.sort_order,
                "shotType": line.shot_type or ("empty" if line.shot_prompt.strip().startswith(("无人", "空镜")) else "character"),
                "prompt": f"{line.scene_prompt.strip()}\n\n{line.shot_prompt.strip()}",
                "coverUrl": asset.cover_url,
                "seedanceUrl": asset.video_url,
                "duration": asset.duration,
                "username": owner.username,
                "userId": owner.id,
                "projectId": project.id,
                "projectName": project.name,
                "taskId": task.id,
                "taskTitle": task.title,
                "referenceCandidates": references,
            }
        )
    return {"items": items}


class RunningHubComparisonIn(BaseModel):
    line_id: str = Field(min_length=1, alias="lineId")
    reference_urls: list[str] = Field(default_factory=list, alias="referenceUrls")
    comparison_mode: str = Field(default="multi_reference", pattern="^(multi_reference|first_frame)$", alias="comparisonMode")

    model_config = {"populate_by_name": True}


@router.post("/runninghub/comparisons", status_code=201)
async def runninghub_comparison_create(
    payload: RunningHubComparisonIn,
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
):
    require_super_admin(user)
    raise HTTPException(410, "该视频渠道已退役，请使用 all in one 视频模型")


@router.post("/runninghub/upload")
async def runninghub_upload(file: UploadFile, user: CurrentUser):
    """同一份测试媒体同时持久化到 TOS、上传 RunningHub。"""
    require_super_admin(user)
    _runninghub_guard()
    content = await file.read()
    if len(content) > 100 * 1024 * 1024:
        raise HTTPException(422, "文件超过 100MB 限制")
    try:
        filename = file.filename or "upload.bin"
        runninghub = await rh_upload_media(content, filename)
        tos_url = await get_storage().put_bytes(safe_key("h3-tests/inputs", filename), content, file.content_type)
        return {**runninghub, "tosUrl": tos_url}
    except RunningHubError as exc:
        raise _runninghub_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc


class RunningHubTaskIn(BaseModel):
    mode: str = Field(default="reference", pattern="^(reference|text|first_frame|first_last)$")
    prompt: str = Field(min_length=1, max_length=8000)
    duration: float = Field(default=8, ge=MIN_DURATION, le=MAX_DURATION)
    aspect_ratio: str = Field(default="16:9 (Widescreen)", alias="aspectRatio")
    images: list[str] = Field(default_factory=list, max_length=6)
    videos: list[str] = Field(default_factory=list, max_length=1)
    audios: list[str] = Field(default_factory=list, max_length=3)
    seed: int | None = Field(default=None, ge=0)
    stage1_megapixels: float = Field(default=DEFAULT_STAGE1_MEGAPIXELS, ge=MEGAPIXELS_MIN, le=MEGAPIXELS_MAX, alias="stage1Megapixels")
    stage2_megapixels: float = Field(default=DEFAULT_STAGE2_MEGAPIXELS, ge=MEGAPIXELS_MIN, le=MEGAPIXELS_MAX, alias="stage2Megapixels")
    text_megapixels: float = Field(default=DEFAULT_TEXT_MEGAPIXELS, ge=MEGAPIXELS_MIN, le=MEGAPIXELS_MAX, alias="textMegapixels")
    first_frame_megapixels: float = Field(default=DEFAULT_FIRST_FRAME_MEGAPIXELS, ge=MEGAPIXELS_MIN, le=MEGAPIXELS_MAX, alias="firstFrameMegapixels")

    model_config = {"populate_by_name": True}


@router.post("/runninghub/tasks", status_code=201, dependencies=[Depends(require_generation_attribution)])
async def runninghub_task_create(payload: RunningHubTaskIn, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    raise HTTPException(410, "该视频渠道已退役，请使用 all in one 视频模型")


class RunningHubQueryIn(BaseModel):
    task_id: str = Field(min_length=1, alias="taskId")

    model_config = {"populate_by_name": True}


@router.post("/runninghub/query")
async def runninghub_task_query(payload: RunningHubQueryIn, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    """查询任务状态，透传 status/results/usage/errorMessage。"""
    require_super_admin(user)
    _runninghub_guard()
    try:
        result = await rh_query_task(payload.task_id)
    except RunningHubError as exc:
        raise _runninghub_error(exc) from exc
    preset = (
        await db.execute(
            select(H3TestPresetModel).where(
                H3TestPresetModel.user_id == user.id,
                H3TestPresetModel.task_id == payload.task_id,
                H3TestPresetModel.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if preset:
        preset.task_status = result.get("status", preset.task_status)
        preset.usage_data = result.get("usage") or {}
        if result.get("status") == "SUCCESS" and not preset.output_media:
            archived = []
            for index, output in enumerate(result.get("results") or []):
                source_url = output.get("url", "")
                if not source_url:
                    continue
                tos_url = await import_remote(source_url, f"h3-tests/videos/{user.id}", f"{payload.task_id}-{index}.mp4")
                archived.append({**output, "sourceUrl": source_url, "url": tos_url})
            preset.output_media = archived
        if preset.output_media:
            result["results"] = preset.output_media
        await db.commit()
    return result
