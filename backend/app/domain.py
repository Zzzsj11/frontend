from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import case, func, or_, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from .agent_attribution import require_generation_attribution
from .auth import CurrentUser, hash_password, password_work, revoke_all_refresh_tokens, stream_session_active, user_public
from .config import settings
from .custom_storyboard import PROMPT_ADMISSION_LIMIT, pending_outlines
from .database import database_session, session_factory
from .error_logging import redact_error_text
from .export_notifications import export_notifications
from .export_space import ExportSpace
from .export_state import locked_export, retire_previous_material_exports
from .generation_constraints import OUTLINE_STALE_SECONDS, PROJECT_TASK_MAX_VIDEOS
from .generation_timing import generation_elapsed_seconds
from .image_download import sign_attachment_url
from .image_model_policy import validate_image_selection
from .jobs import Job, JobExpiredError, jobs
from .material_filename import material_filename, zip_filename
from .material_zip import stream_material_zip
from .media_constraints import normalize_video_duration
from .models import (
    AdminOperationLogModel,
    AdminRoleModel,
    AiModelModel,
    ApiErrorLogModel,
    ChatMessageModel,
    ChatSessionModel,
    DigitalHumanModel,
    DigitalHumanStyleModel,
    GenerationJobModel,
    MaterialExportModel,
    ProjectAudioAssetModel,
    ProjectCastModel,
    ProjectModel,
    ProjectTaskModel,
    PromptOptimizationTaskModel,
    RefreshTokenModel,
    SceneAssetModel,
    ShotAssetModel,
    StoryboardLineCastModel,
    StoryboardLineModel,
    TokenUsageModel,
    UserAdminRoleModel,
    UserModel,
    VoiceAssetModel,
    utcnow,
)
from .rbac import attach_admin_access
from .schemas import (
    AudioTrackUpdate,
    CastUpdate,
    DigitalHumanCreate,
    DigitalHumanUpdate,
    GeneralStoryboardCreate,
    ProjectCreate,
    ProjectUpdate,
    RandomGeneralStoryboardCreate,
    ReorderLines,
    StoryboardLineCreate,
    StoryboardLineGenerate,
    StoryboardLinesBatchGenerate,
    StoryboardLineUpdate,
    StyleCreate,
    TaskCreate,
    TaskUpdate,
    UserAdminRoleUpdate,
    UserCreate,
    UserUpdate,
)
from .storage import download_public_url_to_path, get_storage, is_tos_url, is_user_owned_tos_url, safe_key
from .story_bible import STORY_BIBLE_VERSION, build_ass_story_bible, build_general_story_bible, exact_durations
from .storyboard_batch import (
    StoryboardBatch,
    creation_line,
    creation_response,
    dispatch_random_batch,
    insert_random_videos,
    random_video_templates,
    validate_batch_attribution,
)
from .storyboard_batch_progress import batch_progress
from .storyboard_options import load_general_storyboard_options, resolve_genre_cast_policy
from .storyboard_prompt import (
    PROMPT_VERSION,
    SCHEMA_VERSION,
    finalize_shot_durations,
    generate_ass_story_outline,
    generate_general_story_outline,
    generate_storyboard_line,
    regenerate_ass_scene_segment,
)
from .system_human_media import portrait_file_size
from .token_usage import add_llm_call_log, add_token_usage, normalize_usage
from .usage_quota import consume_daily_quota, reserve_video_admission

router = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)
Db = Depends(database_session)
storyboard_generation_slots = asyncio.Semaphore(settings.storyboard_generation_concurrency)
STORYBOARD_STATUS_RETRY_LIMIT = 3
export_slots = asyncio.Semaphore(settings.export_concurrency)
export_progress_locks: dict[str, asyncio.Lock] = {}


@router.get("/admin/api-errors")
async def list_api_errors(
    user: CurrentUser,
    limit: int = 100,
    offset: int = 0,
    db: AsyncSession = Db,
) -> dict:
    require_admin(user)
    limit = min(500, max(1, limit))
    offset = max(0, offset)
    conditions = [ApiErrorLogModel.deleted_at.is_(None)]
    total = (await db.execute(select(func.count()).select_from(ApiErrorLogModel).where(*conditions))).scalar_one()
    items = list((await db.execute(select(ApiErrorLogModel).where(*conditions).order_by(ApiErrorLogModel.created_at.desc()).limit(limit).offset(offset))).scalars().all())
    return {
        "total": total,
        "items": [
            {
                "id": item.id,
                "errorCode": item.error_code,
                "userId": item.user_id,
                "method": item.method,
                "path": item.path,
                "queryString": item.query_string,
                "statusCode": item.status_code,
                "errorType": item.error_type,
                "message": item.message,
                "requestPayload": item.request_payload,
                "traceback": item.traceback,
                "clientIp": item.client_ip,
                "userAgent": item.user_agent,
                "createdAt": item.created_at.isoformat(),
            }
            for item in items
        ],
    }


@router.delete("/admin/api-errors/{error_id}")
async def delete_api_error(error_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    require_admin(user)
    item = await db.get(ApiErrorLogModel, error_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "错误日志不存在")
    item.deleted_at = utcnow()
    await db.commit()
    return {"ok": True}


def uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def require_admin(user) -> None:
    from .rbac import require_super_admin

    require_super_admin(user)


@router.get("/admin/users")
async def list_users(user: CurrentUser, limit: int = 100, db: AsyncSession = Db) -> list[dict]:
    """用户列表：强制 limit 上限，防止全量拉取拖垮数据库。"""
    require_admin(user)
    limit = min(500, max(1, limit))
    items = (await db.execute(select(UserModel).where(UserModel.deleted_at.is_(None)).order_by(UserModel.created_at).limit(limit))).scalars().all()
    result = []
    for item in items:
        await attach_admin_access(db, item)
        result.append({**user_public(item), "status": item.status, "createdAt": item.created_at.isoformat()})
    return result


@router.post("/admin/users", status_code=201)
async def create_user(payload: UserCreate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    require_admin(user)
    username = payload.username.strip().lower()
    exists = (await db.execute(select(UserModel).where(UserModel.username == username))).scalar_one_or_none()
    if exists:
        raise HTTPException(409, "用户名已存在")
    item = UserModel(
        id=uid("user"),
        username=username,
        password_hash=await password_work(hash_password, payload.password),
        display_name=payload.display_name,
        role=payload.role,
        must_change_password=True,
        daily_chat_limit=payload.daily_chat_limit or settings.daily_chat_limit,
        daily_image_limit=payload.daily_image_limit or settings.daily_image_limit,
        daily_video_limit=payload.daily_video_limit or settings.daily_video_limit,
    )
    db.add(item)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if await db.scalar(select(UserModel.id).where(UserModel.username == username)):
            raise HTTPException(409, "用户名已存在") from None
        raise
    return user_public(item)


@router.patch("/admin/users/{user_id}")
async def update_user(user_id: str, payload: UserUpdate, request: Request, user: CurrentUser, db: AsyncSession = Db) -> dict:
    require_admin(user)
    item = await db.get(UserModel, user_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "用户不存在")
    changes = payload.model_dump(exclude_unset=True)
    if any(value is None for value in changes.values()):
        raise HTTPException(422, "用户字段不能为空")
    if user_id == user.id and (changes.get("role", item.role) != item.role or changes.get("status", item.status) != "active"):
        raise HTTPException(422, "不能停用或降低当前管理员自己的权限")
    before = {key: getattr(item, key) for key in changes}
    security_changed = any(key in changes and changes[key] != getattr(item, key) for key in ("role", "status"))
    for key, value in changes.items():
        setattr(item, key, value)
    if security_changed:
        item.auth_version += 1
        await revoke_all_refresh_tokens(user_id, db)
        if item.role == "user":
            await db.execute(update(UserAdminRoleModel).where(UserAdminRoleModel.user_id == user_id, UserAdminRoleModel.deleted_at.is_(None)).values(deleted_at=utcnow()))
    db.add(
        AdminOperationLogModel(
            id=uid("audit"),
            admin_user_id=user.id,
            action="user.update",
            target_type="user",
            target_id=user_id,
            before_data=before,
            after_data=changes,
            client_ip=request.client.host if request.client else None,
        )
    )
    await db.commit()
    return user_public(item)


@router.put("/admin/users/{user_id}/admin-role")
async def update_user_admin_role(
    user_id: str,
    payload: UserAdminRoleUpdate,
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Db,
) -> dict:
    require_admin(user)
    item = await db.get(UserModel, user_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "用户不存在")
    if user_id == user.id and payload.admin_role_code != "super_admin":
        raise HTTPException(422, "不能移除当前超级管理员自己的权限")
    previous_role = item.role
    before_roles = list(
        (
            await db.execute(
                select(AdminRoleModel.code)
                .join(UserAdminRoleModel, UserAdminRoleModel.role_id == AdminRoleModel.id)
                .where(UserAdminRoleModel.user_id == user_id, UserAdminRoleModel.deleted_at.is_(None))
            )
        )
        .scalars()
        .all()
    )
    now = utcnow()
    links = list(
        (
            await db.execute(
                select(UserAdminRoleModel).where(
                    UserAdminRoleModel.user_id == user_id,
                    UserAdminRoleModel.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for link in links:
        link.deleted_at = now
    if payload.admin_role_code == "none":
        item.role = "user"
    else:
        role = (
            await db.execute(
                select(AdminRoleModel).where(
                    AdminRoleModel.code == payload.admin_role_code,
                    AdminRoleModel.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if not role:
            raise HTTPException(500, "后台角色尚未初始化")
        item.role = "admin"
        reusable = next((link for link in links if link.role_id == role.id), None)
        if reusable:
            reusable.deleted_at = None
        else:
            db.add(UserAdminRoleModel(id=uid("uar"), user_id=user_id, role_id=role.id))
    db.add(
        AdminOperationLogModel(
            id=uid("audit"),
            admin_user_id=user.id,
            action="user.admin_role.update",
            target_type="user",
            target_id=user_id,
            before_data={"roles": before_roles},
            after_data={"role": payload.admin_role_code},
            client_ip=request.client.host if request.client else None,
        )
    )
    expected_roles = set() if payload.admin_role_code == "none" else {payload.admin_role_code}
    if previous_role != item.role or set(before_roles) != expected_roles:
        item.auth_version += 1
        await revoke_all_refresh_tokens(user_id, db)
    await db.commit()
    await attach_admin_access(db, item)
    return user_public(item)


@router.delete("/admin/users/{user_id}")
async def delete_user(user_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    require_admin(user)
    if user_id == user.id:
        raise HTTPException(422, "不能删除当前登录用户")
    item = await db.get(UserModel, user_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "用户不存在")
    now = utcnow()
    item.deleted_at = now
    item.status = "disabled"
    projects = list((await db.execute(select(ProjectModel).where(ProjectModel.user_id == user_id, ProjectModel.deleted_at.is_(None)))).scalars().all())
    task_ids = list(
        (
            await db.execute(
                select(ProjectTaskModel.id).where(ProjectTaskModel.project_id.in_([p.id for p in projects]) if projects else False, ProjectTaskModel.deleted_at.is_(None))
            )
        )
        .scalars()
        .all()
    )
    for project in projects:
        project.deleted_at = now
    await soft_delete_task_tree(db, task_ids, now)
    for model in (RefreshTokenModel, DigitalHumanStyleModel, DigitalHumanModel, ChatSessionModel, GenerationJobModel, MaterialExportModel, ProjectAudioAssetModel):
        await db.execute(update(model).where(model.user_id == user_id, model.deleted_at.is_(None)).values(deleted_at=now))
    session_ids = list((await db.execute(select(ChatSessionModel.id).where(ChatSessionModel.user_id == user_id))).scalars().all())
    if session_ids:
        await db.execute(update(ChatMessageModel).where(ChatMessageModel.session_id.in_(session_ids), ChatMessageModel.deleted_at.is_(None)).values(deleted_at=now))
    await db.commit()
    return {"ok": True}


async def owned_project(db: AsyncSession, user_id: str, project_id: str) -> ProjectModel:
    result = await db.execute(select(ProjectModel).where(ProjectModel.id == project_id, ProjectModel.user_id == user_id, ProjectModel.deleted_at.is_(None)))
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404, "项目不存在")
    return item


async def owned_task(db: AsyncSession, user_id: str, task_id: str) -> ProjectTaskModel:
    result = await db.execute(
        select(ProjectTaskModel)
        .join(ProjectModel, ProjectModel.id == ProjectTaskModel.project_id)
        .where(
            ProjectTaskModel.id == task_id,
            ProjectTaskModel.deleted_at.is_(None),
            ProjectModel.user_id == user_id,
            ProjectModel.deleted_at.is_(None),
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404, "子项目不存在")
    return item


async def owned_line(db: AsyncSession, user_id: str, line_id: str, *, lock_selection: bool = False) -> StoryboardLineModel:
    query = (
        select(StoryboardLineModel)
        .join(ProjectTaskModel, ProjectTaskModel.id == StoryboardLineModel.project_task_id)
        .join(ProjectModel, ProjectModel.id == ProjectTaskModel.project_id)
        .where(
            StoryboardLineModel.id == line_id,
            StoryboardLineModel.deleted_at.is_(None),
            ProjectTaskModel.deleted_at.is_(None),
            ProjectModel.user_id == user_id,
            ProjectModel.deleted_at.is_(None),
        )
    )
    if lock_selection:
        # Hold the saved settings and their active ownership chain until video admission commits.
        query = query.with_for_update(read=True).execution_options(populate_existing=True)
    item = await db.scalar(query)
    if not item:
        raise HTTPException(404, "分镜不存在")
    return item


async def visible_humans(db: AsyncSession, user_id: str, ids: list[str] | None = None) -> list[DigitalHumanModel]:
    query = (
        select(DigitalHumanModel)
        .where(
            DigitalHumanModel.deleted_at.is_(None),
            DigitalHumanModel.status == "active",
            or_(DigitalHumanModel.scope == "system", DigitalHumanModel.user_id == user_id),
        )
        .order_by(
            case((DigitalHumanModel.scope == "private", 0), else_=1),
            DigitalHumanModel.created_at.desc(),
        )
    )
    if ids is not None:
        query = query.where(DigitalHumanModel.id.in_(ids))
    return list((await db.execute(query)).scalars().all())


async def soft_delete_task_tree(db: AsyncSession, task_ids: list[str], now) -> None:
    if not task_ids:
        return
    line_ids = list(
        (await db.execute(select(StoryboardLineModel.id).where(StoryboardLineModel.project_task_id.in_(task_ids), StoryboardLineModel.deleted_at.is_(None)))).scalars().all()
    )
    await db.execute(update(ProjectTaskModel).where(ProjectTaskModel.id.in_(task_ids), ProjectTaskModel.deleted_at.is_(None)).values(deleted_at=now))
    await db.execute(update(ProjectCastModel).where(ProjectCastModel.project_task_id.in_(task_ids), ProjectCastModel.deleted_at.is_(None)).values(deleted_at=now))
    await db.execute(update(MaterialExportModel).where(MaterialExportModel.project_task_id.in_(task_ids), MaterialExportModel.deleted_at.is_(None)).values(deleted_at=now))
    await db.execute(update(GenerationJobModel).where(GenerationJobModel.project_task_id.in_(task_ids), GenerationJobModel.deleted_at.is_(None)).values(deleted_at=now))
    if line_ids:
        await db.execute(update(StoryboardLineModel).where(StoryboardLineModel.id.in_(line_ids), StoryboardLineModel.deleted_at.is_(None)).values(deleted_at=now))
        for model in (StoryboardLineCastModel, SceneAssetModel, ShotAssetModel, VoiceAssetModel):
            column = model.storyboard_line_id
            await db.execute(update(model).where(column.in_(line_ids), model.deleted_at.is_(None)).values(deleted_at=now))


def project_json(item: ProjectModel, tasks: list[ProjectTaskModel] = []) -> dict:
    return {
        "id": item.id,
        "name": item.name,
        "artist": item.artist,
        "songCode": item.song_code,
        "description": item.description,
        "status": item.status,
        "coverUrl": item.cover_url,
        "updatedAt": item.updated_at.isoformat(),
        "tasks": [task_json(task) for task in tasks],
    }


def task_json(item: ProjectTaskModel) -> dict:
    return {
        "id": item.id,
        "projectId": item.project_id,
        "title": item.title,
        "storyboardType": item.storyboard_type,
        "status": item.status,
        "sourceAssUrl": item.source_ass_url,
        "extraRequirement": item.extra_requirement,
        "overallPrompt": item.overall_prompt,
        "storyboardConfig": item.storyboard_config,
        "updatedAt": item.updated_at.isoformat(),
    }


def project_audio_json(item: ProjectAudioAssetModel | None) -> dict | None:
    if not item:
        return None
    return {
        "id": item.id,
        "projectId": item.project_id,
        "filename": item.original_filename,
        "url": item.audio_url,
        "mimeType": item.mime_type,
        "fileSize": item.file_size,
        "duration": item.duration_seconds,
    }


async def video_progress_by_task(db: AsyncSession, task_ids: list[str]) -> dict[str, dict]:
    if not task_ids:
        return {}
    line = StoryboardLineModel
    asset = ShotAssetModel
    has_video = (
        select(asset.id)
        .where(
            asset.storyboard_line_id == line.id,
            asset.deleted_at.is_(None),
            asset.video_url != "",
        )
        .exists()
    )
    rows = await db.execute(
        select(line.project_task_id, func.count(), func.sum(case((has_video, 1), else_=0)))
        .where(line.project_task_id.in_(task_ids), line.deleted_at.is_(None))
        .group_by(line.project_task_id)
    )
    return {task_id: {"total": total, "completed": completed} for task_id, total, completed in rows}


@router.get("/projects")
async def list_projects(user: CurrentUser, db: AsyncSession = Db, limit: int = 100, offset: int = 0) -> list[dict]:
    projects = list(
        (
            await db.execute(
                select(ProjectModel)
                .where(ProjectModel.user_id == user.id, ProjectModel.deleted_at.is_(None))
                .order_by(ProjectModel.sort_order, ProjectModel.updated_at.desc(), ProjectModel.id)
                .limit(max(1, min(limit, 200)))
                .offset(max(0, offset))
            )
        )
        .scalars()
        .all()
    )
    if not projects:
        return []
    tasks = list(
        (
            await db.execute(
                select(ProjectTaskModel)
                .options(
                    load_only(
                        ProjectTaskModel.id,
                        ProjectTaskModel.project_id,
                        ProjectTaskModel.title,
                        ProjectTaskModel.storyboard_type,
                        ProjectTaskModel.status,
                        ProjectTaskModel.updated_at,
                    )
                )
                .where(ProjectTaskModel.project_id.in_([p.id for p in projects]), ProjectTaskModel.deleted_at.is_(None))
                .order_by(ProjectTaskModel.sort_order, ProjectTaskModel.created_at)
            )
        )
        .scalars()
        .all()
    )
    progress = await video_progress_by_task(db, [task.id for task in tasks])
    by_project: dict[str, list[dict]] = {}
    for task in tasks:
        by_project.setdefault(task.project_id, []).append(
            {
                "id": task.id,
                "projectId": task.project_id,
                "title": task.title,
                "storyboardType": task.storyboard_type,
                "videoProgress": progress.get(task.id, {"total": 0, "completed": 0}),
                "status": task.status,
                "updatedAt": task.updated_at.isoformat(),
            }
        )
    export_projects = await db.execute(
        select(ProjectTaskModel.project_id, (MaterialExportModel.status == "cancelled").label("cancelled"))
        .join(MaterialExportModel, MaterialExportModel.project_task_id == ProjectTaskModel.id)
        .where(
            ProjectTaskModel.project_id.in_([project.id for project in projects]),
            ProjectTaskModel.deleted_at.is_(None),
            MaterialExportModel.user_id == user.id,
            MaterialExportModel.export_kind.in_(("materials", "project_materials")),
            MaterialExportModel.deleted_at.is_(None),
            MaterialExportModel.status.in_(("queued", "running", "cancelling", "cancelled")),
        )
        .distinct()
    )
    active_export_projects, cancelled_export_projects = set(), set()
    for project_id, cancelled in export_projects:
        (cancelled_export_projects if cancelled else active_export_projects).add(project_id)
    return [
        {
            **project_json(project),
            "tasks": by_project.get(project.id, []),
            **({"hasActiveMaterialExports": True} if project.id in active_export_projects else {}),
            **({"hasCancelledMaterialExports": True} if project.id in cancelled_export_projects else {}),
        }
        for project in projects
    ]


class ReorderRequest(BaseModel):
    order: list[str]


@router.patch("/projects/reorder")
async def reorder_projects(payload: ReorderRequest, user: CurrentUser, db: AsyncSession = Db) -> dict:
    """批量更新歌曲项目的排序。{order: ["id1","id2",...]}"""
    for index, project_id in enumerate(payload.order):
        await db.execute(update(ProjectModel).where(ProjectModel.id == project_id, ProjectModel.user_id == user.id, ProjectModel.deleted_at.is_(None)).values(sort_order=index))
    await db.commit()
    return {"ok": True}


@router.patch("/projects/{project_id}/tasks/reorder")
async def reorder_tasks(project_id: str, payload: ReorderRequest, user: CurrentUser, db: AsyncSession = Db) -> dict:
    """批量更新子项目的排序。{order: ["id1","id2",...]}"""
    await owned_project(db, user.id, project_id)
    for index, task_id in enumerate(payload.order):
        await db.execute(
            update(ProjectTaskModel)
            .where(ProjectTaskModel.id == task_id, ProjectTaskModel.project_id == project_id, ProjectTaskModel.deleted_at.is_(None))
            .values(sort_order=index)
        )
    await db.commit()
    return {"ok": True}


@router.post("/projects", status_code=201)
async def create_project(payload: ProjectCreate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    item = ProjectModel(id=uid("project"), user_id=user.id, **payload.model_dump())
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return project_json(item)


@router.patch("/projects/{project_id}")
async def update_project(project_id: str, payload: ProjectUpdate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    item = await owned_project(db, user.id, project_id)
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(item, key, value)
    await db.commit()
    await db.refresh(item)
    return project_json(item)


@router.delete("/projects/{project_id}")
async def delete_project(project_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    item = await owned_project(db, user.id, project_id)
    now = utcnow()
    item.deleted_at = now
    task_ids = list((await db.execute(select(ProjectTaskModel.id).where(ProjectTaskModel.project_id == item.id, ProjectTaskModel.deleted_at.is_(None)))).scalars().all())
    await soft_delete_task_tree(db, task_ids, now)
    await db.execute(
        update(ProjectAudioAssetModel).where(ProjectAudioAssetModel.project_id == item.id, ProjectAudioAssetModel.deleted_at.is_(None)).values(deleted_at=now, is_current=False)
    )
    await db.commit()
    return {"ok": True}


@router.post("/projects/{project_id}/tasks", status_code=201)
async def create_task(project_id: str, payload: TaskCreate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    await owned_project(db, user.id, project_id)
    data = payload.model_dump()
    for server_field in ("creationRequestDigest", "creationBatchId", "serverManaged"):
        data["storyboard_config"].pop(server_field, None)
    item = ProjectTaskModel(id=uid("task"), project_id=project_id, **data)
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return task_json(item)


@router.get("/storyboards/general/options")
async def general_storyboard_options(user: CurrentUser, db: AsyncSession = Db) -> dict:
    """通用分镜生成弹窗选项：曲风三级树 + 季节/年龄段/画面风格/画幅（管理后台可配，软删生效）。"""
    return await load_general_storyboard_options(db)


async def _create_general_task(
    db: AsyncSession,
    *,
    project_id: str,
    title: str,
    storyboard_type: str,
    status: str,
    extra_requirement: str,
    overall_prompt: str,
    config: dict,
    cast_ids: list[str],
    task_id: str | None = None,
) -> ProjectTaskModel:
    task = ProjectTaskModel(
        id=task_id or uid("task"),
        project_id=project_id,
        title=title,
        storyboard_type=storyboard_type,
        status=status,
        extra_requirement=extra_requirement,
        overall_prompt=overall_prompt,
        storyboard_config=config,
    )
    db.add(task)
    await db.flush()
    for index, human_id in enumerate(cast_ids):
        db.add(ProjectCastModel(id=uid("cast"), project_task_id=task.id, digital_human_id=human_id, sort_order=index))
    return task


def _validate_video_selection(model: AiModelModel, ratio: str, resolution: str) -> None:
    from .all_in_one_catalog import VIDEO_MODEL_CODES

    caps = model.capabilities or {}
    if model.code not in VIDEO_MODEL_CODES:
        raise HTTPException(422, "该视频模型已退役，请选择当前视频目录中的模型")
    if ratio not in (caps.get("ratios") or [ratio]) or resolution not in (caps.get("resolutions") or [resolution]):
        raise HTTPException(422, "所选视频模型不支持当前画幅或清晰度")


@router.post("/projects/{project_id}/storyboards/general", status_code=201, dependencies=[Depends(validate_batch_attribution)])
async def create_general_storyboard(
    project_id: str,
    payload: GeneralStoryboardCreate,
    user: CurrentUser,
    db: AsyncSession = Db,
    compact: bool = False,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict:
    await owned_project(db, user.id, project_id)
    batch = None
    if compact:
        batch = await StoryboardBatch.begin(db, user.id, project_id, "general", idempotency_key, payload)
        existing = await batch.replay(db)
        if existing:
            return existing
    for code, modality in [(payload.image_model, "image"), (payload.video_model, "video")]:
        model = (
            await db.execute(
                select(AiModelModel).where(AiModelModel.code == code, AiModelModel.modality == modality, AiModelModel.status == "active", AiModelModel.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
        if not model:
            label = {"chat": "文本", "image": "图片", "video": "视频", "audio": "音频"}.get(modality, "生成")
            raise HTTPException(422, f"不支持或已停用的{label}模型：{code}")
        if modality == "image":
            validate_image_selection(code, model.capabilities or {}, size=payload.ratio, resolution=payload.image_resolution)
        else:
            _validate_video_selection(model, payload.ratio, payload.resolution)
    total = payload.empty_shot_count + payload.character_shot_count
    if total < 1:
        raise HTTPException(422, "至少需要一个分镜")
    cast_policy = await resolve_genre_cast_policy(db, payload.genre, payload.secondary_category, payload.tertiary_category)
    cast_ids = list(dict.fromkeys(payload.digital_human_ids))
    cast_selection_mode = "manual" if cast_ids else "none"
    if payload.character_shot_count and not cast_ids:
        if cast_policy == "required":
            raise HTTPException(422, "当前分类必须手动选择至少一个角色")
    visible = await visible_humans(db, user.id, cast_ids)
    if len({item.id for item in visible}) != len(set(cast_ids)):
        raise HTTPException(422, "包含不可用角色")
    config = payload.model_dump(mode="json")
    config["digital_human_ids"] = cast_ids
    config["cast_policy"] = cast_policy
    config["cast_selection_mode"] = cast_selection_mode
    title_base = f"定制通用分镜-{utcnow().astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d-%H-%M-%S')}"
    try:
        durations = exact_durations(payload.total_duration, total, model.capabilities or {})
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    config["total_duration"] = sum(durations)
    text_models = None
    humans_by_id = {human.id: human for human in visible}
    selected_humans = [humans_by_id[cast_id] for cast_id in cast_ids]
    if compact:
        from .custom_storyboard import enqueue_custom_outline, reserve_custom_batch_quota, wake_managed_storyboard

        text_models = await reserve_custom_batch_quota(db, user, payload.group_count, total)
        config.update(serverManaged=True, creationRequestDigest=batch.digest, creationBatchId=batch.id)
    results = []
    for group_index in range(payload.group_count):
        title = title_base if payload.group_count == 1 else f"{title_base}-{group_index + 1:02d}"
        group_config = {**config, "group_index": group_index + 1}
        task = await _create_general_task(
            db,
            project_id=project_id,
            task_id=batch.task_ids[group_index] if batch else None,
            title=title,
            storyboard_type="general",
            status="parsed",
            extra_requirement=payload.extra_requirement,
            overall_prompt=payload.overall_prompt,
            config=group_config,
            cast_ids=cast_ids,
        )
        group_lines = []
        for index, duration in enumerate(durations):
            line = StoryboardLineModel(
                id=uid("line"),
                project_task_id=task.id,
                sort_order=index,
                source="general",
                shot_type="empty",
                planned_duration=duration,
                scene_prompt="",
                shot_prompt="",
                shot_options={
                    "ratio": payload.ratio,
                    "resolution": payload.resolution,
                    "imageModel": payload.image_model,
                    "imageResolution": payload.image_resolution,
                    "videoModel": payload.video_model,
                    "duration": normalize_video_duration(duration, model.capabilities or {}),
                    "outlineStatus": "pending",
                },
                generation_status="pending",
            )
            db.add(line)
            group_lines.append(line)
        if compact:
            await enqueue_custom_outline(db, task, user, selected_humans, [line.id for line in group_lines], text_models)
        results.append(
            {
                "taskId": task.id,
                "projectId": project_id,
                "title": title,
                "status": task.status,
                "cast": cast_ids,
                "totalDuration": sum(durations),
                "storyboardConfig": task.storyboard_config,
                "lines": [creation_line(line) for line in group_lines] if not compact or group_index == 0 else [],
            }
        )
    await db.commit()
    if compact:
        await wake_managed_storyboard("general_outline")
    return creation_response(results, compact)


@router.post("/projects/{project_id}/storyboards/general/random", status_code=201, dependencies=[Depends(validate_batch_attribution)])
async def create_random_general_storyboard(
    project_id: str,
    payload: RandomGeneralStoryboardCreate,
    user: CurrentUser,
    db: AsyncSession = Db,
    compact: bool = False,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict:
    """Create same-prompt text-to-video lines without outline or scene generation."""
    await owned_project(db, user.id, project_id)
    batch = None
    if compact:
        batch = await StoryboardBatch.begin(db, user.id, project_id, "general_random", idempotency_key, payload)
        existing = await batch.replay(db)
        if existing:
            return existing
    model = (
        await db.execute(
            select(AiModelModel).where(
                AiModelModel.code == payload.video_model,
                AiModelModel.modality == "video",
                AiModelModel.status == "active",
                AiModelModel.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if not model:
        raise HTTPException(422, f"不支持或已停用的视频模型：{payload.video_model}")
    _validate_video_selection(model, payload.ratio, payload.resolution)
    total = payload.empty_shot_count + payload.character_shot_count
    if total < 1:
        raise HTTPException(422, "至少需要一个分镜")
    try:
        durations = exact_durations(payload.total_duration, total, model.capabilities or {})
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    music_path = " / ".join(value for value in (payload.genre, payload.secondary_category, payload.tertiary_category) if value)
    common_prompt_parts = [
        f"音乐属性：{music_path}。",
    ]
    extra_requirement = payload.extra_requirement.strip()
    if extra_requirement:
        sentence_end = "" if extra_requirement.endswith(("。", "！", "？", ".", "!", "?", "…")) else "。"
        common_prompt_parts.append(f"额外要求：{extra_requirement}{sentence_end}")
    common_prompt = "".join(common_prompt_parts)
    empty_prompt = common_prompt + "【空镜】画面中不得出现人物、人影或可识别的人体主体；请自由设计环境、景物、光影与镜头运动。"
    # 随机通用分镜不在应用层预设人物身份、外貌或服装；视频模型仅依据用户输入
    # 自行生成内容。标记只用于让用户明确看到该镜没有代码拼装的人物设定。
    character_prompt = common_prompt + "【随机生成】"
    title_base = f"随机通用分镜-{utcnow().astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d-%H-%M-%S')}"
    config = {
        **payload.model_dump(mode="json"),
        "total_duration": sum(durations),
        "empty_prompt": empty_prompt,
        "character_prompt": character_prompt,
        "character_prompt_policy": "video_model_random_v3",
        "outlineSkipped": True,
    }
    if compact:
        config.update(serverManaged=True, creationRequestDigest=batch.digest, creationBatchId=batch.id)
    results = []
    # Evenly distribute empty shots across the timeline instead of placing all
    # environment shots at the beginning.
    empty_positions = {min(total - 1, int(index * total / payload.empty_shot_count)) for index in range(payload.empty_shot_count)} if payload.empty_shot_count else set()
    shot_types = ["empty" if index in empty_positions else "character" for index in range(total)]
    templates = []
    job_ids = []
    if compact:
        from .main import require_active_model

        model, provider = await require_active_model(db, payload.video_model, "video")
        templates = await random_video_templates(db, user, payload, model, provider, durations, shot_types, {"empty": empty_prompt, "character": character_prompt})
        await reserve_video_admission(db, user.id, count=total * payload.group_count)
    for group_index in range(payload.group_count):
        title = title_base if payload.group_count == 1 else f"{title_base}-{group_index + 1:02d}"
        group_config = {**config, "group_index": group_index + 1}
        task = await _create_general_task(
            db,
            project_id=project_id,
            task_id=batch.task_ids[group_index] if batch else None,
            title=title,
            storyboard_type="general_random",
            status="ready",
            extra_requirement=payload.extra_requirement,
            overall_prompt=common_prompt,
            config=group_config,
            cast_ids=[],
        )
        group_lines = []
        for index, (duration, shot_type) in enumerate(zip(durations, shot_types, strict=True)):
            if shot_type == "empty":
                prompt = empty_prompt
            else:
                prompt = character_prompt
            options = {
                "ratio": payload.ratio,
                "resolution": payload.resolution,
                "videoModel": payload.video_model,
                "duration": normalize_video_duration(duration, model.capabilities or {}),
            }
            line = StoryboardLineModel(
                id=uid("line"),
                project_task_id=task.id,
                sort_order=index,
                source="general_random",
                shot_type=shot_type,
                planned_duration=duration,
                scene_prompt="",
                shot_prompt=prompt,
                shot_options=options,
                generation_status="succeeded",
            )
            db.add(line)
            group_lines.append(line)
        if compact:
            job_ids.extend(await insert_random_videos(db, user.id, task, group_lines, templates))
        results.append(
            {
                "taskId": task.id,
                "projectId": project_id,
                "title": title,
                "status": "ready",
                "cast": [],
                "totalDuration": sum(durations),
                "storyboardConfig": task.storyboard_config,
                "lines": [creation_line(line) for line in group_lines] if not compact or group_index == 0 else [],
            }
        )
    await db.commit()
    if compact:
        await dispatch_random_batch(job_ids, templates[0])
    return creation_response(results, compact)


@router.get("/tasks/{task_id}/storyboard-batch-progress")
async def get_storyboard_batch_progress(task_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    task = await owned_task(db, user.id, task_id)
    return await batch_progress(db, user.id, task)


@router.get("/tasks/{task_id}")
async def get_task(task_id: str, user: CurrentUser, db: AsyncSession = Db, history: bool = True) -> dict:
    task = await owned_task(db, user.id, task_id)
    lines = list(
        (
            await db.execute(
                select(StoryboardLineModel).where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None)).order_by(StoryboardLineModel.sort_order)
            )
        )
        .scalars()
        .all()
    )
    cast = list(
        (await db.execute(select(ProjectCastModel).where(ProjectCastModel.project_task_id == task.id, ProjectCastModel.deleted_at.is_(None)).order_by(ProjectCastModel.sort_order)))
        .scalars()
        .all()
    )
    line_cast = list(
        (
            await db.execute(
                select(StoryboardLineCastModel).where(
                    StoryboardLineCastModel.storyboard_line_id.in_([line.id for line in lines]) if lines else False, StoryboardLineCastModel.deleted_at.is_(None)
                )
            )
        )
        .scalars()
        .all()
    )
    casts: dict[str, list[str]] = {}
    for link in line_cast:
        casts.setdefault(link.storyboard_line_id, []).append(link.digital_human_id)
    # P2 切换路径瘦身：history=false 只读取当前资产，历史数量单独 GROUP BY 统计，
    # 避免已完成任务的全部历史媒体对象进入 ORM 和 Python 内存。
    line_ids = [line.id for line in lines]
    asset_counts: dict[str, dict[str, int]] = {"scene": {}, "shot": {}, "voice": {}}

    async def _asset_rows(model, kind: str):
        conditions = [
            model.storyboard_line_id.in_(line_ids) if line_ids else False,
            model.deleted_at.is_(None),
        ]
        if not history:
            count = func.count(model.id)
            if model is ShotAssetModel:
                count = count.filter(model.video_url != "")
            count_rows = (await db.execute(select(model.storyboard_line_id, count).where(*conditions).group_by(model.storyboard_line_id))).all()
            asset_counts[kind] = {line_id: int(count) for line_id, count in count_rows}
            conditions.append(model.is_current.is_(True))
        return list((await db.execute(select(model).where(*conditions).order_by(model.created_at))).scalars().all())

    scenes_by_line: dict[str, list[SceneAssetModel]] = {}
    for asset in await _asset_rows(SceneAssetModel, "scene"):
        scenes_by_line.setdefault(asset.storyboard_line_id, []).append(asset)
    shots_by_line: dict[str, list[ShotAssetModel]] = {}
    for asset in await _asset_rows(ShotAssetModel, "shot"):
        shots_by_line.setdefault(asset.storyboard_line_id, []).append(asset)
    voices_by_line: dict[str, list[VoiceAssetModel]] = {}
    for asset in await _asset_rows(VoiceAssetModel, "voice"):
        voices_by_line.setdefault(asset.storyboard_line_id, []).append(asset)
    generation_job_ids = {asset.generation_job_id for assets in shots_by_line.values() for asset in assets if asset.generation_job_id}
    generation_jobs = list((await db.execute(select(GenerationJobModel).where(GenerationJobModel.id.in_(generation_job_ids)))).scalars().all()) if generation_job_ids else []
    job_elapsed = {
        job.id: generation_elapsed_seconds(
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )
        for job in generation_jobs
    }
    ranked = (
        select(
            GenerationJobModel.id,
            func.row_number().over(partition_by=GenerationJobModel.storyboard_line_id, order_by=(GenerationJobModel.created_at.desc(), GenerationJobModel.id.desc())).label("rank"),
        )
        .where(GenerationJobModel.storyboard_line_id.in_(line_ids), GenerationJobModel.kind == "storyboard_line", GenerationJobModel.deleted_at.is_(None))
        .subquery()
    )
    latest_rows = (
        await db.scalars(
            select(GenerationJobModel)
            .join(ranked, ranked.c.id == GenerationJobModel.id)
            .where(ranked.c.rank == 1)
            .options(load_only(GenerationJobModel.id, GenerationJobModel.storyboard_line_id, GenerationJobModel.created_at, GenerationJobModel.finished_at))
        )
    ).all()
    latest_prompt_job = {row.storyboard_line_id: row for row in latest_rows}
    project_audio = (
        await db.execute(
            select(ProjectAudioAssetModel).where(
                ProjectAudioAssetModel.project_id == task.project_id,
                ProjectAudioAssetModel.user_id == user.id,
                ProjectAudioAssetModel.is_current.is_(True),
                ProjectAudioAssetModel.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    return {
        **task_json(task),
        "projectAudio": project_audio_json(project_audio),
        "cast": [item.digital_human_id for item in cast],
        "lines": [
            _line_json_from_assets(
                line,
                casts.get(line.id, []),
                scenes_by_line.get(line.id, []),
                shots_by_line.get(line.id, []),
                voices_by_line.get(line.id, []),
                include_history=history,
                asset_counts={
                    "scene": asset_counts["scene"].get(line.id, 0),
                    "shot": asset_counts["shot"].get(line.id, 0),
                    "voice": asset_counts["voice"].get(line.id, 0),
                }
                if not history
                else None,
                job_elapsed_seconds=job_elapsed,
                prompt_job=latest_prompt_job.get(line.id),
            )
            for line in lines
        ],
    }


@router.patch("/tasks/{task_id}/audio-track")
async def update_audio_track(task_id: str, payload: AudioTrackUpdate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    task = await owned_task(db, user.id, task_id)
    await db.refresh(task, with_for_update=True)
    task.storyboard_config = {**(task.storyboard_config or {}), **payload.model_dump()}
    await db.commit()
    return payload.model_dump()


@router.patch("/tasks/{task_id}")
async def update_task(task_id: str, payload: TaskUpdate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    item = await owned_task(db, user.id, task_id)
    changes = payload.model_dump(exclude_unset=True)
    if "storyboard_config" in changes:
        await db.refresh(item, with_for_update=True)
        submitted = dict(changes["storyboard_config"] or {})
        for server_field in ("creationRequestDigest", "creationBatchId", "serverManaged"):
            submitted.pop(server_field, None)
        changes["storyboard_config"] = {**(item.storyboard_config or {}), **submitted}
    for key, value in changes.items():
        setattr(item, key, value)
    await db.commit()
    await db.refresh(item)
    return task_json(item)


async def _apply_story_bible_to_lines(db: AsyncSession, lines: list[StoryboardLineModel], plans: list[dict], *, now) -> None:
    line_ids = [line.id for line in lines]
    await db.execute(
        update(StoryboardLineCastModel).where(StoryboardLineCastModel.storyboard_line_id.in_(line_ids), StoryboardLineCastModel.deleted_at.is_(None)).values(deleted_at=now)
    )
    for line, plan in zip(lines, plans, strict=True):
        line.shot_type = plan["shotType"]
        line.planned_duration = float(normalize_video_duration(plan["materialDuration"], (line.shot_options or {}).get("videoModel")))
        line.shot_options = {
            **(line.shot_options or {}),
            "duration": normalize_video_duration(line.planned_duration, (line.shot_options or {}).get("videoModel")),
            "sourceDuration": plan["sourceDuration"],
            "gapBefore": plan["gapBefore"],
            "gapAfter": plan["gapAfter"],
            "gapAfterAllocation": plan["gapAfterAllocation"],
            "materialDuration": plan["materialDuration"],
            "outlineIntent": plan["intent"],
            "locationId": plan["locationId"],
            "locationChange": plan["locationChange"],
            "characterAction": plan["characterAction"],
            "emotionalFocus": plan["emotionalFocus"],
            "cameraPurpose": plan["cameraPurpose"],
            "motifIds": plan["motifIds"],
            "outlineStatus": plan.get("outlineStatus", "ready"),
            "sceneIndex": plan.get("sceneIndex"),
            "wardrobeByCharacter": plan.get("wardrobeByCharacter") or {},
        }
        line.scene_prompt = ""
        line.shot_prompt = ""
        line.generation_status = "pending"
        line.generation_error = None
        line.prompt_context_hash = None
        for index, human_id in enumerate(plan["requiredCharacterIds"]):
            db.add(StoryboardLineCastModel(id=uid("linecast"), storyboard_line_id=line.id, digital_human_id=human_id, sort_order=index))


def _persist_llm_calls(
    db: AsyncSession,
    calls: list[dict] | None,
    *,
    default_operation: str,
    user_id: str,
    project_id: str | None,
    project_task_id: str | None,
    storyboard_line_id: str | None = None,
    generation_job_id: str | None = None,
    operation_suffix: str = "",
) -> None:
    """把一次 LLM 编排的调用记录同时落 token 账本与 llm_call_logs 全量留痕（请求快照、返回原文、耗时）。"""
    for call in calls or []:
        operation = f"{call.get('operation') or default_operation}{operation_suffix}"
        provider = "all-in-one" if str(call.get("model") or settings.llm_model).endswith("-all-in-one") else (settings.llm_channel or "openai-compatible")
        add_token_usage(
            db,
            operation=operation,
            provider=provider,
            model=call.get("model") or settings.llm_model,
            usage=call.get("usage"),
            user_id=user_id,
            project_id=project_id,
            project_task_id=project_task_id,
            storyboard_line_id=storyboard_line_id,
            generation_job_id=generation_job_id,
            request_id=call.get("requestId"),
        )
        add_llm_call_log(
            db,
            operation=operation,
            provider=provider,
            model=call.get("model") or settings.llm_model,
            usage=call.get("usage"),
            user_id=user_id,
            project_id=project_id,
            project_task_id=project_task_id,
            storyboard_line_id=storyboard_line_id,
            generation_job_id=generation_job_id,
            request_id=call.get("requestId"),
            status=call.get("status") or "ok",
            error=call.get("error") or "",
            duration_ms=int(call.get("durationMs") or 0),
            request_messages=call.get("requestMessages"),
            response_text=call.get("responseText") or "",
            prompt_key=call.get("promptKey") or "",
            prompt_version=int(call.get("promptVersion") or 0),
        )


async def _run_ass_outline_generation(
    *,
    task_id: str,
    user_id: str,
    project_id: str,
    segments: list[dict],
    selected_humans: list[dict],
    role_ids: list[str],
    emotion: dict,
    extra_requirement: str,
    job: Job | None = None,
) -> dict[str, Any]:
    """后台执行 ASS 两轮大纲生成；进度写 storyboard_config.outlineProgress 供 SSE 轮询推送。"""

    async def on_progress(progress: dict) -> None:
        async with session_factory() as progress_session:
            item = await progress_session.get(ProjectTaskModel, task_id, with_for_update=True)
            if not item or item.deleted_at is not None:
                return
            config = dict(item.storyboard_config or {})
            active_id = (config.get("outlineProgress") or {}).get("jobId")
            if job and active_id and active_id != job.id:
                return
            config["outlineProgress"] = {**progress, **({"jobId": job.id} if job else {})}
            item.storyboard_config = config
            await progress_session.commit()
        if job:
            done = int(progress.get("stagesDone") or progress.get("segmentsDone") or 0)
            total = max(1, int(progress.get("stagesTotal") or progress.get("segmentsTotal") or 1))
            await jobs.update_progress(job, 10 + min(75, int(done / total * 75)))

    async with session_factory() as session:
        task = await session.get(ProjectTaskModel, task_id)
        if not task or task.deleted_at is not None:
            return
        await session.commit()  # Release the checkout during model I/O.
        try:
            outline = await generate_ass_story_outline(
                segments=segments,
                emotion=emotion,
                selected_humans=selected_humans,
                extra_requirement=extra_requirement,
                on_progress=on_progress,
            )
        except Exception as exc:
            _persist_llm_calls(
                session,
                getattr(exc, "usage_records", None),
                default_operation="ass_scene_plan",
                user_id=user_id,
                project_id=project_id,
                project_task_id=task_id,
                generation_job_id=job.id if job else None,
                operation_suffix="_failed",
            )
            await session.refresh(task, with_for_update=True)
            config = dict(task.storyboard_config or {})
            config["outlineProgress"] = {"phase": "error", "segmentsDone": 0, "segmentsTotal": 0, "error": f"ASS 分镜大纲生成失败：{exc}"[:300]}
            task.storyboard_config = config
            task.status = "outline_failed"
            await session.commit()
            if getattr(exc, "usage_records", None):
                exc.usage_recorded = True
            raise
        story_bible = await build_ass_story_bible(
            segments=segments,
            emotion=emotion,
            role_ids=role_ids,
            extra_requirement=extra_requirement,
            outline=outline,
        )
        lines = list(
            (
                await session.execute(
                    select(StoryboardLineModel)
                    .where(StoryboardLineModel.project_task_id == task_id, StoryboardLineModel.deleted_at.is_(None))
                    .order_by(StoryboardLineModel.sort_order)
                )
            )
            .scalars()
            .all()
        )
        await session.refresh(task, with_for_update=True)
        config = dict(task.storyboard_config or {})
        config["storyBible"] = story_bible
        config["outlineProtocolVersion"] = outline.get("protocolVersion", "v1")
        config.pop("outlineProgress", None)
        task.storyboard_config = config
        task.status = "generating"
        await _apply_story_bible_to_lines(session, lines, story_bible["shots"], now=utcnow())
        _persist_llm_calls(
            session,
            outline["usageRecords"],
            default_operation="ass_story_outline",
            user_id=user_id,
            project_id=project_id,
            project_task_id=task_id,
            generation_job_id=job.id if job else None,
        )
        await session.commit()
        return {"taskId": task_id, "storyBibleVersion": story_bible.get("version") or STORY_BIBLE_VERSION}


def _identity_only_human(item: DigitalHumanModel) -> dict[str, str]:
    """发送给分镜模型的最小人物身份信息，禁止人物库服装/年代/曲风污染当前 MV。"""
    identity = "，".join(value for value in (item.age_description, item.gender) if value) or item.name
    return {
        "id": item.id,
        "name": item.name,
        "gender": item.gender or "",
        "ageDescription": item.age_description or "",
        "identityDescription": identity,
    }


def _general_character_composition(shot: dict, config: dict, selected_humans: list[dict]) -> dict | None:
    if shot.get("shotType") != "character":
        return None
    humans_by_id = {str(item.get("id")): item for item in selected_humans}
    selected = [humans_by_id[item_id] for item_id in shot.get("requiredCharacterIds", []) if item_id in humans_by_id]
    if selected:
        demographics = ["".join(value for value in (str(item.get("ageDescription") or ""), str(item.get("gender") or "")) if value) or "人物" for item in selected]
    else:
        gender = str(config.get("gender") or "人物")
        age = str(config.get("age_group") or "")
        if gender in {"男女", "女女", "男男"}:
            genders = {"男女": ("男性", "女性"), "女女": ("女性", "女性"), "男男": ("男性", "男性")}[gender]
            demographics = [f"{age}{item}" for item in genders]
        elif gender.startswith("多"):
            demographics = [f"{age}{gender}"]
        else:
            demographics = [f"{age}{'女性' if gender == '女' else '男性' if gender == '男' else gender}"]
    count = len(demographics)
    count_label = {1: "单人", 2: "双人", 3: "三人"}.get(count, f"{count}人")
    demographic_label = "/".join(demographics)
    return {
        "count": count,
        "countLabel": count_label,
        "demographicLabel": demographic_label,
        "label": f"人物镜*{count_label}*{demographic_label}",
        "protagonists": [str(item.get("identityDescription") or item.get("name") or demographics[index]) for index, item in enumerate(selected)],
    }


async def _apply_general_outline_to_lines(
    db: AsyncSession,
    lines: list[StoryboardLineModel],
    shots: list[dict],
    durations: list[float],
    *,
    config: dict,
    selected_humans: list[dict],
) -> None:
    """将通用分镜大纲结果回填到占位 lines（镜头类型、人物、时长与大纲字段）。"""
    now = utcnow()
    line_ids = [line.id for line in lines]
    await db.execute(
        update(StoryboardLineCastModel).where(StoryboardLineCastModel.storyboard_line_id.in_(line_ids), StoryboardLineCastModel.deleted_at.is_(None)).values(deleted_at=now)
    )
    for line, shot, duration in zip(lines, shots, durations, strict=True):
        character_composition = _general_character_composition(shot, config, selected_humans)
        line.shot_type = shot["shotType"]
        line.planned_duration = duration
        line.shot_options = {
            **(line.shot_options or {}),
            "duration": normalize_video_duration(duration, config.get("video_model")),
            "outlineScene": shot["outlineScene"],
            "outlineShot": shot["outlineShot"],
            "outlineIntent": shot["intent"],
            "characterAction": shot["characterAction"],
            "emotionalFocus": shot["emotionalFocus"],
            "cameraPurpose": shot["cameraPurpose"],
            "wardrobeGroupIndex": shot.get("wardrobeGroupIndex"),
            "wardrobeIntent": shot.get("wardrobeIntent") or "",
            "wardrobeByCharacter": shot.get("wardrobeByCharacter") or {},
            "outlineStatus": "ready",
        }
        if character_composition:
            line.shot_options["characterComposition"] = character_composition
        else:
            line.shot_options.pop("characterComposition", None)
        line.generation_status = "pending"
        line.generation_error = None
        line.prompt_context_hash = None
        for index, human_id in enumerate(shot["requiredCharacterIds"]):
            db.add(StoryboardLineCastModel(id=uid("linecast"), storyboard_line_id=line.id, digital_human_id=human_id, sort_order=index))


async def _run_general_outline_generation(
    *,
    task_id: str,
    user_id: str,
    project_id: str,
    selected_humans: list[dict],
    job: Job | None = None,
) -> dict[str, Any]:
    """后台执行通用分镜大纲生成；进度写 storyboard_config.outlineProgress 供 SSE 轮询推送。"""

    async def on_progress(progress: dict) -> None:
        async with session_factory() as progress_session:
            item = await progress_session.get(ProjectTaskModel, task_id, with_for_update=True)
            if not item or item.deleted_at is not None:
                return
            config = dict(item.storyboard_config or {})
            active_id = (config.get("outlineProgress") or {}).get("jobId")
            if job and active_id and active_id != job.id:
                return
            config["outlineProgress"] = {**progress, **({"jobId": job.id} if job else {})}
            item.storyboard_config = config
            await progress_session.commit()
        if job:
            done = int(progress.get("shotsDone") or 0)
            total = max(1, int(progress.get("shotsTotal") or 1))
            await jobs.update_progress(job, 10 + min(75, int(done / total * 75)))

    async with session_factory() as session:
        task = await session.get(ProjectTaskModel, task_id)
        if not task or task.deleted_at is not None:
            return
        managed = bool(job and job.request.get("initialLinesPending"))
        if managed and job.request.get("initialOutlineApplied"):
            return {"taskId": task.id, "storyBibleVersion": STORY_BIBLE_VERSION}
        config = dict(task.storyboard_config or {})
        empty_count = int(config.get("empty_shot_count", 0))
        character_count = int(config.get("character_shot_count", 0))
        total = empty_count + character_count
        try:
            video_model = (
                await session.execute(
                    select(AiModelModel).where(
                        AiModelModel.code == config.get("video_model"),
                        AiModelModel.modality == "video",
                        AiModelModel.status == "active",
                        AiModelModel.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if video_model is None:
                raise ValueError("视频模型不可用，请重新选择模型")
            durations = exact_durations(config.get("total_duration", 0), total, video_model.capabilities or {})
            config["total_duration"] = sum(durations)
            await session.commit()  # Subsequent progress writes use short transactions.
            outline = await generate_general_story_outline(config=config, selected_humans=selected_humans, on_progress=on_progress)
        except Exception as exc:
            _persist_llm_calls(
                session,
                getattr(exc, "usage_records", None),
                default_operation="general_story_outline",
                user_id=user_id,
                project_id=project_id,
                project_task_id=task_id,
                generation_job_id=job.id if job else None,
                operation_suffix="_failed",
            )
            await session.refresh(task, with_for_update=True)
            failed_config = dict(task.storyboard_config or {})
            failed_config["outlineProgress"] = {"phase": "error", "shotsDone": 0, "shotsTotal": total, "error": f"通用分镜大纲生成失败：{exc}"[:300]}
            task.storyboard_config = failed_config
            task.status = "outline_failed"
            await session.commit()
            if getattr(exc, "usage_records", None):
                exc.usage_recorded = True
            raise
        for shot in outline["shots"]:
            composition = _general_character_composition(shot, config, selected_humans)
            if composition:
                shot["characterComposition"] = composition
        story_bible = await build_general_story_bible(config=config, shots=outline["shots"], durations=durations)
        lines = list(
            (
                await session.execute(
                    select(StoryboardLineModel)
                    .where(StoryboardLineModel.project_task_id == task_id, StoryboardLineModel.deleted_at.is_(None))
                    .order_by(StoryboardLineModel.sort_order)
                )
            )
            .scalars()
            .all()
        )
        await session.refresh(task, with_for_update=True)
        if managed:
            stored = await session.get(GenerationJobModel, job.id, with_for_update=True)
            if not stored or stored.deleted_at or stored.worker_id != job.worker_id:
                raise JobExpiredError("定制分镜大纲已删除或被其他 Worker 接管")
            stored.request = {**stored.request, "initialOutlineApplied": True}
        done_config = dict(task.storyboard_config or {})
        done_config["total_duration"] = sum(durations)
        done_config["storyBible"] = story_bible
        done_config["outlineProtocolVersion"] = outline.get("protocolVersion", "v1")
        done_config.pop("outlineProgress", None)
        task.storyboard_config = done_config
        task.status = "generating"
        await _apply_general_outline_to_lines(
            session,
            lines,
            outline["shots"],
            durations,
            config=config,
            selected_humans=selected_humans,
        )
        _persist_llm_calls(
            session,
            outline["usageRecords"],
            default_operation="general_story_outline",
            user_id=user_id,
            project_id=project_id,
            project_task_id=task_id,
            generation_job_id=job.id if job else None,
        )
        await session.commit()
        return {"taskId": task_id, "storyBibleVersion": story_bible.get("version") or STORY_BIBLE_VERSION}


@router.post("/tasks/{task_id}/storyboard-outline/regenerate", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def regenerate_storyboard_outline(task_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    await db.scalar(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    task = await owned_task(db, user.id, task_id)
    task = (await db.execute(select(ProjectTaskModel).where(ProjectTaskModel.id == task.id).with_for_update().execution_options(populate_existing=True))).scalar_one()
    if task.storyboard_type not in ("ass", "general"):
        raise HTTPException(422, "该分镜类型不支持生成全局大纲")
    current_progress = (task.storyboard_config or {}).get("outlineProgress") or {}
    if current_progress.get("phase") == "segment_retry":
        raise HTTPException(409, "场景段正在重新生成中，请等待本轮完成后再生成全局大纲")
    if task.status == "outlining":
        # 进度回调会持续刷新 updated_at；超过阈值未刷新视为后台任务丢失（服务重启等）的僵尸状态，放行重新生成
        # sqlite 读回的 updated_at 不带时区，与 aware 的 utcnow 相减前需要补齐
        updated_at = task.updated_at
        if updated_at and updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=utcnow().tzinfo)
        stale_seconds = (utcnow() - updated_at).total_seconds() if updated_at else 999999
        if stale_seconds < OUTLINE_STALE_SECONDS or await db.scalar(
            select(GenerationJobModel.id)
            .where(
                GenerationJobModel.project_task_id == task_id,
                GenerationJobModel.kind.in_(("ass_outline", "general_outline")),
                GenerationJobModel.status.in_(("queued", "running")),
                GenerationJobModel.deleted_at.is_(None),
            )
            .limit(1)
        ):
            raise HTTPException(409, "分镜大纲正在生成中，请等待本轮完成后再提交")
    if (task.storyboard_config or {}).get("serverManaged") and task.status == "generating":
        raise HTTPException(409, "后台正在生成本组初次提示词，请等待当前批次完成")
    cast_links = list(
        (await db.execute(select(ProjectCastModel).where(ProjectCastModel.project_task_id == task.id, ProjectCastModel.deleted_at.is_(None)).order_by(ProjectCastModel.sort_order)))
        .scalars()
        .all()
    )
    role_ids = [item.digital_human_id for item in cast_links]
    humans = await visible_humans(db, user.id, role_ids)
    human_by_id = {item.id: item for item in humans}
    selected_humans = [_identity_only_human(item) for human_id in role_ids if (item := human_by_id.get(human_id))]
    config_for_cast = dict(task.storyboard_config or {})
    if not selected_humans and (task.storyboard_type != "general" or int(config_for_cast.get("character_shot_count", 0)) > 0):
        raise HTTPException(422, "该任务还未选择人物，请先在人物栏选择人物后再生成分镜大纲")
    if task.storyboard_type == "general":
        video_model = (
            await db.execute(
                select(AiModelModel).where(
                    AiModelModel.code == config_for_cast.get("video_model"),
                    AiModelModel.modality == "video",
                    AiModelModel.status == "active",
                    AiModelModel.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if video_model is None:
            raise HTTPException(422, "视频模型不可用，请重新选择模型")
        count = int(config_for_cast.get("empty_shot_count", 0)) + int(config_for_cast.get("character_shot_count", 0))
        try:
            durations = exact_durations(config_for_cast.get("total_duration", 0), count, video_model.capabilities or {})
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        task.storyboard_config = {**config_for_cast, "total_duration": sum(durations)}
    await consume_daily_quota(db, user_id=user.id, category="chat", commit=False)

    if task.storyboard_type == "general":
        config = dict(task.storyboard_config or {})
        config.pop("serverManaged", None)
        shots_total = int(config.get("empty_shot_count", 0)) + int(config.get("character_shot_count", 0))
        progress = {"phase": "generating", "shotsDone": 0, "shotsTotal": shots_total, "startedAt": utcnow().isoformat()}
        job = await jobs.enqueue(
            db,
            "general_outline",
            {"selected_humans": selected_humans, "_provider": "internal"},
            user_id=user.id,
            project_id=task.project_id,
            project_task_id=task.id,
        )
        progress["jobId"] = job.id
        config["outlineProgress"] = progress
        task.storyboard_config = config
        task.status = "outlining"
        await db.commit()
        await jobs.dispatch(job, run_storyboard_job)
        return {"taskId": task.id, "jobId": job.id, "status": "outlining", "progress": progress}

    lines = list(
        (
            await db.execute(
                select(StoryboardLineModel).where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None)).order_by(StoryboardLineModel.sort_order)
            )
        )
        .scalars()
        .all()
    )
    segments = [
        {
            "index": line.sort_order,
            "start": line.start_time,
            "end": line.end_time,
            "lyrics": line.lyrics,
            "segmentType": (line.shot_options or {}).get("segmentType", "lyric"),
            "timelineLabel": (line.shot_options or {}).get("timelineLabel") or line.lyrics,
        }
        for line in lines
    ]
    progress = {"phase": "planning", "segmentsDone": 0, "segmentsTotal": 0, "startedAt": utcnow().isoformat()}
    config = dict(task.storyboard_config or {})
    job = await jobs.enqueue(
        db,
        "ass_outline",
        {
            "segments": segments,
            "selected_humans": selected_humans,
            "role_ids": role_ids,
            "emotion": (task.storyboard_config or {}).get("songEmotion") or {},
            "extra_requirement": task.extra_requirement or "",
            "_provider": "internal",
        },
        user_id=user.id,
        project_id=task.project_id,
        project_task_id=task.id,
    )
    progress["jobId"] = job.id
    config["outlineProgress"] = progress
    task.storyboard_config = config
    task.status = "outlining"
    await db.commit()
    await jobs.dispatch(job, run_storyboard_job)
    return {"taskId": task.id, "jobId": job.id, "status": "outlining", "progress": progress}


@router.get("/tasks/{task_id}/storyboard-outline/events")
async def storyboard_outline_events(task_id: str, request: Request, user: CurrentUser, db: AsyncSession = Db) -> StreamingResponse:
    """大纲生成进度的 SSE 推送：轮询任务行的 status 与 outlineProgress，终态后关闭。"""
    await owned_task(db, user.id, task_id)

    await db.close()

    async def stream():
        last = None
        while not await request.is_disconnected() and await stream_session_active(request, user.id):
            async with session_factory() as session:
                current = (
                    await session.execute(
                        select(ProjectTaskModel)
                        .join(ProjectModel, ProjectModel.id == ProjectTaskModel.project_id)
                        .where(
                            ProjectTaskModel.id == task_id,
                            ProjectTaskModel.deleted_at.is_(None),
                            ProjectModel.user_id == user.id,
                            ProjectModel.deleted_at.is_(None),
                        )
                    )
                ).scalar_one_or_none()
            if not current:
                return
            progress = (current.storyboard_config or {}).get("outlineProgress") or {}
            has_outline = current.status == "outlining"
            has_segment_retry = progress.get("phase") == "segment_retry"
            marker = (current.status, json.dumps(progress, sort_keys=True, ensure_ascii=False))
            if marker != last:
                payload = {"type": "outline", "taskId": task_id, "status": current.status, "progress": progress}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                last = marker
            if not has_outline and not has_segment_retry:
                return
            await asyncio.sleep(0.75)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _run_segment_retry(
    *,
    task_id: str,
    scene_index: int,
    segments: list[dict],
    scene_plan: list[dict],
    story_bible: dict[str, Any],
    selected_humans: list[dict],
    extra_requirement: str,
    emotion: dict,
    role_ids: list[str],
    user_id: str,
    project_id: str,
    job: Job | None = None,
) -> dict[str, Any]:
    """后台执行单个场景段的重新生成，完成后更新 storyBible 与分镜行。"""
    old_shots = list(story_bible.get("shots") or [])
    try:
        result = await regenerate_ass_scene_segment(
            segments=segments,
            scene_plan=scene_plan,
            scene_index=scene_index,
            global_visual=story_bible.get("globalVisual") or {},
            emotion=emotion,
            selected_humans=selected_humans,
            extra_requirement=extra_requirement,
        )
    except Exception as exc:
        async with session_factory() as session:
            task = await session.get(ProjectTaskModel, task_id)
            if not task or task.deleted_at is not None:
                return
            _persist_llm_calls(
                session,
                getattr(exc, "usage_records", None),
                default_operation="ass_scene_segment",
                user_id=user_id,
                project_id=project_id,
                project_task_id=task_id,
                generation_job_id=job.id if job else None,
            )
            config = dict(task.storyboard_config or {})
            config["outlineProgress"] = {"phase": "segment_retry_failed", "sceneIndex": scene_index, "error": str(exc)[:300]}
            task.storyboard_config = config
            await session.commit()
        if getattr(exc, "usage_records", None):
            exc.usage_recorded = True
        raise
    async with session_factory() as session:
        task = await session.get(ProjectTaskModel, task_id)
        if not task or task.deleted_at is not None:
            return
        lines = list(
            (
                await session.execute(
                    select(StoryboardLineModel)
                    .where(StoryboardLineModel.project_task_id == task_id, StoryboardLineModel.deleted_at.is_(None))
                    .order_by(StoryboardLineModel.sort_order)
                )
            )
            .scalars()
            .all()
        )
        shot_start, shot_count = result["shotStart"], result["shotCount"]
        updated_shots = old_shots[:shot_start] + result["shots"] + old_shots[shot_start + shot_count :]
        for position, shot in enumerate(updated_shots):
            shot["index"] = position
        finalize_shot_durations(updated_shots, segments)
        prefix = f"s{scene_index + 1}."
        merged_outline = {
            "globalVisual": story_bible.get("globalVisual"),
            "locations": story_bible.get("locations") or [],
            "motifs": [m for m in (story_bible.get("motifs") or []) if not str(m.get("id") or "").startswith(prefix)] + result["motifs"],
            "scenePlan": scene_plan,
            "failedSegments": [item for item in (story_bible.get("failedSegments") or []) if item.get("sceneIndex") != scene_index],
            "shots": updated_shots,
        }
        new_bible = await build_ass_story_bible(
            segments=segments,
            emotion=emotion,
            role_ids=role_ids,
            extra_requirement=extra_requirement or "",
            outline=merged_outline,
        )
        config = dict(task.storyboard_config or {})
        config["storyBible"] = new_bible
        config.pop("outlineProgress", None)
        task.storyboard_config = config
        target_lines = lines[shot_start : shot_start + shot_count]
        segment_plans = new_bible["shots"][shot_start : shot_start + shot_count]
        await _apply_story_bible_to_lines(session, target_lines, segment_plans, now=utcnow())
        _persist_llm_calls(
            session,
            result["usageRecords"],
            default_operation="ass_scene_segment",
            user_id=user_id,
            project_id=project_id,
            project_task_id=task_id,
            generation_job_id=job.id if job else None,
        )
        await session.commit()
        if job:
            await jobs.update_progress(job, 95)
        return {"taskId": task_id, "sceneIndex": scene_index, "shotStart": shot_start, "shotCount": shot_count}


def _is_deadlock_error(exc: BaseException) -> bool:
    """PostgreSQL deadlock SQLSTATE is stable even when wrapped by SQLAlchemy/asyncpg."""
    current: BaseException | None = exc
    while current is not None:
        if getattr(current, "sqlstate", None) == "40P01" or getattr(current, "pgcode", None) == "40P01":
            return True
        current = getattr(current, "orig", None) or current.__cause__
    return "DeadlockDetectedError" in type(exc).__name__ or "deadlock detected" in str(exc).lower()


_pending_status_refreshes: dict[tuple[asyncio.AbstractEventLoop, str], asyncio.Task] = {}


async def _refresh_storyboard_status_for_task(task_id: str) -> None:
    # Only coalesce callers whose line transactions committed before this read.
    key = (asyncio.get_running_loop(), task_id)
    task = _pending_status_refreshes.get(key)
    if task is None:

        async def refresh():
            try:
                await asyncio.sleep(0.025)
            finally:
                _pending_status_refreshes.pop(key, None)
            await _read_storyboard_status_for_task(task_id)

        task = _pending_status_refreshes[key] = asyncio.create_task(refresh())
    await asyncio.shield(task)


async def _read_storyboard_status_for_task(task_id: str) -> None:
    """Aggregate project status in a standalone transaction with bounded deadlock retries.

    Keeping this transaction separate is important: prompt persistence inserts usage rows
    whose foreign keys hold KEY SHARE locks on the project task. Trying to upgrade that
    transaction to FOR UPDATE is the lock-order inversion that caused production deadlocks.
    """
    for attempt in range(1, STORYBOARD_STATUS_RETRY_LIMIT + 1):
        try:
            async with session_factory() as session:
                task = (
                    await session.execute(select(ProjectTaskModel).where(ProjectTaskModel.id == task_id, ProjectTaskModel.deleted_at.is_(None)).with_for_update())
                ).scalar_one_or_none()
                if task is None:
                    return
                await _refresh_storyboard_status(session, task, lock_task=False)
                await session.commit()
            return
        except DBAPIError as exc:
            if not _is_deadlock_error(exc) or attempt == STORYBOARD_STATUS_RETRY_LIMIT:
                raise
            await asyncio.sleep(0.05 * (2 ** (attempt - 1)))


async def _persist_storyboard_line_failure(job: Job, line_id: str, task_id: str, exc: Exception) -> None:
    async with session_factory() as session:
        line = await session.get(StoryboardLineModel, line_id)
        task = await session.get(ProjectTaskModel, task_id)
        if not line or line.deleted_at is not None or not task or task.deleted_at is not None:
            raise exc
        line.generation_status, line.generation_error = "failed", redact_error_text(str(exc))
        failed_calls = getattr(exc, "usage_records", None) or [{"operation": "storyboard_line", "usage": getattr(exc, "usage", {}), "requestId": getattr(exc, "request_id", None)}]
        _persist_llm_calls(
            session,
            failed_calls,
            default_operation="storyboard_line",
            user_id=job.user_id,
            project_id=job.project_id,
            project_task_id=task.id,
            storyboard_line_id=line.id,
            generation_job_id=job.id,
            operation_suffix="_failed",
        )
        await session.commit()
    try:
        await _refresh_storyboard_status_for_task(task_id)
    except Exception:
        logger.exception("storyboard status refresh failed after line failure", extra={"task_id": task_id, "line_id": line_id})


async def _run_storyboard_line_generation(job: Job) -> dict[str, Any]:
    """Replay one storyboard prompt job exclusively from its durable request snapshot."""
    request = dict(job.request or {})
    line_id = str(job.storyboard_line_id or "")
    task_id = str(job.project_task_id or "")
    if not line_id or not task_id or not job.user_id:
        raise RuntimeError("逐镜分镜工单缺少用户、任务或分镜标识")
    # 模型调用期间不持有数据库连接；高并发提示词只占网络协程，DB仅用于前后两个短事务。
    async with session_factory() as read_session:
        line = await read_session.get(StoryboardLineModel, line_id)
        task = await read_session.get(ProjectTaskModel, task_id)
        if not line or line.deleted_at is not None or not task or task.deleted_at is not None:
            raise RuntimeError("逐镜分镜工单关联的数据不存在")
        storyboard_type = task.storyboard_type
    try:
        async with storyboard_generation_slots:
            try:
                from .text_admission import text_slot

                # 排队不占供应商执行超时预算；内部调用复用此槽位，修复轮不再排队。
                async with text_slot():
                    result = await asyncio.wait_for(
                        generate_storyboard_line(
                            source=str(request.get("source") or storyboard_type),
                            current=dict(request.get("current") or {}),
                            full_context=dict(request.get("full_context") or {}),
                            allowed_humans=list(request.get("allowed_humans") or []),
                        ),
                        timeout=settings.storyboard_line_timeout_seconds,
                    )
            except TimeoutError as exc:
                raise TimeoutError(f"逐镜提示词生成超过{max(1, settings.storyboard_line_timeout_seconds // 60)}分钟，已判定失败，请重新生成") from exc
        async with session_factory() as session:
            line = await session.get(StoryboardLineModel, line_id)
            task = await session.get(ProjectTaskModel, task_id)
            if not line or line.deleted_at is not None or not task or task.deleted_at is not None:
                raise RuntimeError("逐镜分镜工单完成时关联数据已被删除")
            line.scene_prompt, line.shot_prompt = result["scenePrompt"], result["shotPrompt"]
            line.generation_status = "succeeded"
            line.prompt_context_hash = str(request.get("context_hash") or "") or None
            line.generated_at = utcnow()
            if task.storyboard_type == "ass":
                links = list(
                    (
                        await session.execute(
                            select(StoryboardLineCastModel).where(
                                StoryboardLineCastModel.storyboard_line_id == line.id,
                                StoryboardLineCastModel.deleted_at.is_(None),
                            )
                        )
                    ).scalars()
                )
                for item in links:
                    item.deleted_at = utcnow()
                for index, human_id in enumerate(result["digitalHumanIds"]):
                    session.add(StoryboardLineCastModel(id=uid("linecast"), storyboard_line_id=line.id, digital_human_id=human_id, sort_order=index))
            usage_records = result.get("usageRecords") or [{"operation": "storyboard_line", "usage": result.get("usage"), "requestId": result.get("requestId")}]
            _persist_llm_calls(
                session,
                usage_records,
                default_operation="storyboard_line",
                user_id=job.user_id,
                project_id=job.project_id,
                project_task_id=task.id,
                storyboard_line_id=line.id,
                generation_job_id=job.id,
            )
            await session.commit()
    except Exception as exc:
        await _persist_storyboard_line_failure(job, line_id, task_id, exc)
        exc.usage_recorded = True
        raise
    try:
        await _refresh_storyboard_status_for_task(task_id)
    except Exception:
        # The generated prompts and their usage are already durable. Do not turn a
        # successful model call into a failed job solely because summary refresh failed.
        logger.exception("storyboard status refresh failed after line success", extra={"task_id": task_id, "line_id": line_id})
    slim_records = [{key: value for key, value in call.items() if key not in ("requestMessages", "responseText")} for call in result.get("usageRecords") or []]
    return {**result, "usageRecords": slim_records}


async def run_storyboard_job(job: Job) -> dict[str, Any]:
    """Replay a persisted outline/segment job using only its durable request snapshot."""
    request = dict(job.request or {})
    task_id = str(job.project_task_id or request.get("task_id") or "")
    if not task_id or not job.user_id or not job.project_id:
        raise RuntimeError("分镜工单缺少用户、项目或任务标识")
    try:
        if job.kind == "ass_outline":
            return await _run_ass_outline_generation(
                task_id=task_id,
                user_id=job.user_id,
                project_id=job.project_id,
                segments=list(request.get("segments") or []),
                selected_humans=list(request.get("selected_humans") or []),
                role_ids=list(request.get("role_ids") or []),
                emotion=dict(request.get("emotion") or {}),
                extra_requirement=str(request.get("extra_requirement") or ""),
                job=job,
            )
        if job.kind == "general_outline":
            return await _run_general_outline_generation(
                task_id=task_id,
                user_id=job.user_id,
                project_id=job.project_id,
                selected_humans=list(request.get("selected_humans") or []),
                job=job,
            )
        if job.kind == "storyboard_line":
            return await _run_storyboard_line_generation(job)
        if job.kind == "ass_segment_retry":
            return await _run_segment_retry(
                task_id=task_id,
                scene_index=int(request["scene_index"]),
                segments=list(request.get("segments") or []),
                scene_plan=list(request.get("scene_plan") or []),
                story_bible=dict(request.get("story_bible") or {}),
                selected_humans=list(request.get("selected_humans") or []),
                extra_requirement=str(request.get("extra_requirement") or ""),
                emotion=dict(request.get("emotion") or {}),
                role_ids=list(request.get("role_ids") or []),
                user_id=job.user_id,
                project_id=job.project_id,
                job=job,
            )
        raise RuntimeError(f"不支持的分镜工单类型：{job.kind}")
    except Exception as exc:
        # Catch failures outside the provider call too (for example story-bible
        # assembly or database application) so the domain state never remains
        # indefinitely in outlining/segment_retry after a durable job fails.
        # A single prompt-line failure is represented by that line and must not
        # be mislabeled as a whole-outline failure.
        if job.kind == "storyboard_line" or isinstance(exc, JobExpiredError):
            raise
        async with session_factory() as session:
            task = await session.get(ProjectTaskModel, task_id)
            if task and task.deleted_at is None:
                config = dict(task.storyboard_config or {})
                current = dict(config.get("outlineProgress") or {})
                if job.kind == "ass_segment_retry":
                    current.update({"phase": "segment_retry_failed", "sceneIndex": request.get("scene_index"), "error": str(exc)[:300], "jobId": job.id})
                else:
                    current.update({"phase": "error", "error": f"分镜大纲生成失败：{exc}"[:300], "jobId": job.id})
                    task.status = "outline_failed"
                config["outlineProgress"] = current
                task.storyboard_config = config
                await session.commit()
        raise


@router.post("/tasks/{task_id}/storyboard-outline/segments/{scene_index}/regenerate", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def regenerate_storyboard_outline_segment(task_id: str, scene_index: int, user: CurrentUser, db: AsyncSession = Db) -> dict:
    await db.scalar(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    task = await owned_task(db, user.id, task_id)
    task = (await db.execute(select(ProjectTaskModel).where(ProjectTaskModel.id == task.id).with_for_update().execution_options(populate_existing=True))).scalar_one()
    if task.storyboard_type != "ass":
        raise HTTPException(422, "只有 ASS 分镜支持场景段重试")
    if task.status == "outlining":
        raise HTTPException(409, "全局大纲正在生成中，请等待本轮完成后再重试场景段")
    story_bible = dict((task.storyboard_config or {}).get("storyBible") or {})
    scene_plan = story_bible.get("scenePlan") or []
    if not 0 <= scene_index < len(scene_plan):
        raise HTTPException(422, "场景段序号超出范围")
    lines = list(
        (
            await db.execute(
                select(StoryboardLineModel).where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None)).order_by(StoryboardLineModel.sort_order)
            )
        )
        .scalars()
        .all()
    )
    cast_links = list(
        (await db.execute(select(ProjectCastModel).where(ProjectCastModel.project_task_id == task.id, ProjectCastModel.deleted_at.is_(None)).order_by(ProjectCastModel.sort_order)))
        .scalars()
        .all()
    )
    role_ids = [item.digital_human_id for item in cast_links]
    humans = await visible_humans(db, user.id, role_ids)
    human_by_id = {item.id: item for item in humans}
    selected_humans = [_identity_only_human(item) for human_id in role_ids if (item := human_by_id.get(human_id))]
    if not selected_humans:
        raise HTTPException(422, "该任务还未选择人物，请先在人物栏选择人物后再重试场景段")
    segments = [
        {
            "index": line.sort_order,
            "start": line.start_time,
            "end": line.end_time,
            "lyrics": line.lyrics,
            "segmentType": (line.shot_options or {}).get("segmentType", "lyric"),
            "timelineLabel": (line.shot_options or {}).get("timelineLabel") or line.lyrics,
        }
        for line in lines
    ]
    old_shots = list(story_bible.get("shots") or [])
    if len(old_shots) != len(segments):
        raise HTTPException(422, "分镜数据与时间轴不一致，请重新生成全局大纲")
    # 幂等：该场景段正在后台重试中
    current_progress = (task.storyboard_config or {}).get("outlineProgress") or {}
    if current_progress.get("phase") == "segment_retry":
        raise HTTPException(409, "已有场景段正在重新生成中，请等待本轮完成后再提交")
    await consume_daily_quota(db, user_id=user.id, category="chat", commit=False)
    emotion = (task.storyboard_config or {}).get("songEmotion") or {}
    progress = {"phase": "segment_retry", "sceneIndex": scene_index, "startedAt": utcnow().isoformat()}
    config = dict(task.storyboard_config or {})
    job = await jobs.enqueue(
        db,
        "ass_segment_retry",
        {
            "scene_index": scene_index,
            "segments": segments,
            "scene_plan": scene_plan,
            "story_bible": story_bible,
            "selected_humans": selected_humans,
            "extra_requirement": task.extra_requirement or "",
            "emotion": emotion,
            "role_ids": role_ids,
            "_provider": "internal",
        },
        user_id=user.id,
        project_id=task.project_id,
        project_task_id=task.id,
    )
    progress["jobId"] = job.id
    config["outlineProgress"] = progress
    task.storyboard_config = config
    await db.commit()
    await jobs.dispatch(job, run_storyboard_job)
    return {"taskId": task.id, "jobId": job.id, "sceneIndex": scene_index, "status": "segment_retrying", "progress": progress}


@router.delete("/tasks/{task_id}")
async def delete_task(task_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    item = await owned_task(db, user.id, task_id)
    await soft_delete_task_tree(db, [item.id], utcnow())
    await db.commit()
    return {"ok": True}


@router.get("/digital-human-styles")
async def list_styles(user: CurrentUser, db: AsyncSession = Db) -> list[dict]:
    items = list(
        (
            await db.execute(
                select(DigitalHumanStyleModel)
                .where(DigitalHumanStyleModel.deleted_at.is_(None), or_(DigitalHumanStyleModel.scope == "system", DigitalHumanStyleModel.user_id == user.id))
                .order_by(DigitalHumanStyleModel.sort_order)
            )
        )
        .scalars()
        .all()
    )
    return [{"id": item.id, "name": item.name, "scope": item.scope, "readOnly": item.scope == "system"} for item in items]


@router.post("/digital-human-styles", status_code=201)
async def create_style(payload: StyleCreate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    name = payload.name.strip()
    if not name:
        raise HTTPException(422, "分类名称不能为空")
    await db.scalar(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    existing = await db.scalar(
        select(DigitalHumanStyleModel)
        .where(
            DigitalHumanStyleModel.name == name,
            DigitalHumanStyleModel.deleted_at.is_(None),
            or_(DigitalHumanStyleModel.scope == "system", DigitalHumanStyleModel.user_id == user.id),
        )
        .order_by(DigitalHumanStyleModel.scope.desc(), DigitalHumanStyleModel.id)
        .limit(1)
    )
    if existing:
        return {"id": existing.id, "name": existing.name, "scope": existing.scope, "readOnly": existing.scope == "system"}
    item = DigitalHumanStyleModel(id=uid("style"), user_id=user.id, name=name, scope="private")
    db.add(item)
    await db.commit()
    return {"id": item.id, "name": item.name, "scope": item.scope, "readOnly": False}


@router.patch("/digital-human-styles/{style_id}")
async def rename_style(style_id: str, payload: StyleCreate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    name = payload.name.strip()
    if not name:
        raise HTTPException(422, "分类名称不能为空")
    await db.scalar(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    style = await db.scalar(
        select(DigitalHumanStyleModel)
        .where(
            DigitalHumanStyleModel.id == style_id,
            DigitalHumanStyleModel.user_id == user.id,
            DigitalHumanStyleModel.scope == "private",
            DigitalHumanStyleModel.deleted_at.is_(None),
        )
        .with_for_update()
    )
    if not style:
        raise HTTPException(404, "私有分类不存在")
    target = await db.scalar(
        select(DigitalHumanStyleModel)
        .where(
            DigitalHumanStyleModel.id != style_id,
            DigitalHumanStyleModel.name == name,
            DigitalHumanStyleModel.deleted_at.is_(None),
            or_(DigitalHumanStyleModel.scope == "system", DigitalHumanStyleModel.user_id == user.id),
        )
        .order_by(DigitalHumanStyleModel.scope.desc(), DigitalHumanStyleModel.id)
        .limit(1)
    )
    if target:
        await db.execute(
            update(DigitalHumanModel)
            .where(DigitalHumanModel.user_id == user.id, DigitalHumanModel.scope == "private", DigitalHumanModel.style_id == style_id, DigitalHumanModel.deleted_at.is_(None))
            .values(style_id=target.id)
        )
        style.deleted_at = utcnow()
    else:
        style.name = name
    await db.commit()
    return {"id": (target or style).id, "name": name}


@router.delete("/digital-human-styles/{style_id}")
async def delete_style(style_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    result = await db.execute(
        select(DigitalHumanStyleModel).where(
            DigitalHumanStyleModel.id == style_id, DigitalHumanStyleModel.user_id == user.id, DigitalHumanStyleModel.scope == "private", DigitalHumanStyleModel.deleted_at.is_(None)
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404, "分类不存在")
    item.deleted_at = utcnow()
    await db.execute(
        update(DigitalHumanModel).where(DigitalHumanModel.style_id == style_id, DigitalHumanModel.user_id == user.id, DigitalHumanModel.deleted_at.is_(None)).values(style_id=None)
    )
    await db.commit()
    return {"ok": True}


def human_json(item: DigitalHumanModel, style_name: str | None = None) -> dict:
    return {
        "id": item.id,
        "name": item.name,
        "styleId": item.style_id,
        "style": style_name or "未分类",
        "avatar": item.avatar_thumbnail_url or item.avatar_url,
        "originalAvatar": item.avatar_url,
        "assetAvatarUrl": item.asset_avatar_url,
        "providerAssetAvatarUrls": {
            "yinghe": item.asset_avatar_url,
        },
        "description": item.description,
        "avatarPrompt": item.avatar_prompt,
        "assetCode": item.asset_code,
        "gender": item.gender,
        "ageDescription": item.age_description,
        "appearanceStyle": item.appearance_style,
        "clothingDescription": item.clothing_description,
        "suitableMusicStyles": item.suitable_music_styles,
        "systemPrompt": item.system_prompt,
        "scope": item.scope,
        "readOnly": item.scope == "system",
    }


@router.get("/digital-humans")
async def list_humans(user: CurrentUser, db: AsyncSession = Db) -> list[dict]:
    items = await visible_humans(db, user.id)
    style_ids = [item.style_id for item in items if item.style_id]
    styles = {
        item.id: item.name for item in (await db.execute(select(DigitalHumanStyleModel).where(DigitalHumanStyleModel.id.in_(style_ids) if style_ids else False))).scalars().all()
    }
    return [human_json(item, styles.get(item.style_id)) for item in items]


async def _sync_human_asset_avatar(human: DigitalHumanModel) -> None:
    """将人物原图注册到英合虚拟人物素材库，生成视频时用 asset:// 链接替代原始 TOS 路径以通过真人人脸校验。"""
    if settings.llm_channel == "all-in-one":
        return
    from .error_logging import log_background_error
    from .providers import create_real_face_asset

    if not human.avatar_url or human.asset_avatar_url:
        return
    try:
        human.asset_avatar_url = await asyncio.wait_for(create_real_face_asset(human.avatar_url, name=f"mv-{human.asset_code or human.id}"), timeout=30)
    except Exception as exc:
        await log_background_error(
            user_id=human.user_id,
            path="/v3/assets",
            error_type="AssetError",
            message=f"digital human yinghe asset create failed: {human.id}: {exc}",
        )


async def _try_portrait_file_size(url: str | None, user_id: str) -> int | None:
    if not url or not is_user_owned_tos_url(url, user_id):
        return None
    try:
        if is_tos_url(url):
            async with httpx.AsyncClient(timeout=3, follow_redirects=False) as client:
                response = await client.head(url, headers={"Accept-Encoding": "identity"})
                response.raise_for_status()
                size = int(response.headers.get("Content-Length", "0"))
                return size if size > 0 else None
        return await asyncio.wait_for(asyncio.to_thread(portrait_file_size, url), timeout=3)
    except Exception:
        logger.warning("Unable to read portrait file size; export will use estimated signing")
        return None


@router.post("/digital-humans", status_code=201)
async def create_human(payload: DigitalHumanCreate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    if not is_user_owned_tos_url(payload.avatar_url, user.id) or (payload.avatar_thumbnail_url and not is_user_owned_tos_url(payload.avatar_thumbnail_url, user.id)):
        raise HTTPException(422, "角色图片必须先上传到当前用户的素材目录")
    human_id = uid("dh")
    if payload.source_job_id:
        job = await db.scalar(
            select(GenerationJobModel)
            .where(
                GenerationJobModel.id == payload.source_job_id,
                GenerationJobModel.user_id == user.id,
                GenerationJobModel.kind == "image",
                GenerationJobModel.deleted_at.is_(None),
            )
            .with_for_update()
        )
        if not job or job.status != "succeeded" or payload.avatar_url not in ((job.result or {}).get("urls") or []):
            raise HTTPException(422, "人物图片与已完成的生成工单不匹配")
        human_id = "dh-" + uuid.uuid5(uuid.NAMESPACE_URL, f"mv:portrait:{user.id}:{job.id}").hex
        existing = await db.get(DigitalHumanModel, human_id)
        if existing:
            if existing.deleted_at:
                raise HTTPException(410, "人物已删除")
            style = await db.get(DigitalHumanStyleModel, existing.style_id) if existing.style_id else None
            return human_json(existing, style.name if style else None)
    style = None
    if payload.style_id:
        style = await db.get(DigitalHumanStyleModel, payload.style_id)
        if not style or style.deleted_at is not None or (style.scope != "system" and style.user_id != user.id):
            raise HTTPException(422, "角色分类不可用")
    size = await _try_portrait_file_size(payload.avatar_url, user.id)
    item = DigitalHumanModel(id=human_id, user_id=user.id, scope="private", avatar_file_size=size, **payload.model_dump(exclude={"source_job_id"}))
    db.add(item)
    await db.commit()
    await _sync_human_asset_avatar(item)
    await db.commit()
    return human_json(item, style.name if style else None)


@router.patch("/digital-humans/{human_id}")
async def update_human(human_id: str, payload: DigitalHumanUpdate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    result = await db.execute(
        select(DigitalHumanModel).where(
            DigitalHumanModel.id == human_id, DigitalHumanModel.user_id == user.id, DigitalHumanModel.scope == "private", DigitalHumanModel.deleted_at.is_(None)
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404, "私有角色不存在")
    if payload.style_id:
        style = await db.get(DigitalHumanStyleModel, payload.style_id)
        if not style or style.deleted_at is not None or (style.scope != "system" and style.user_id != user.id):
            raise HTTPException(422, "角色分类不可用")
    for key, value in payload.model_dump(exclude_unset=True).items():
        if key in {"avatar_url", "avatar_thumbnail_url"} and value and not is_user_owned_tos_url(str(value), user.id):
            raise HTTPException(422, "角色图片必须存储在当前用户的素材目录")
        setattr(item, key, value)
    # 换图后旧资产链接失效，必须重新注册。
    if "avatar_url" in payload.model_dump(exclude_unset=True):
        item.asset_avatar_url = None
        item.avatar_file_size = await _try_portrait_file_size(item.avatar_url, user.id)
        await db.commit()
        await _sync_human_asset_avatar(item)
    await db.commit()
    return human_json(item)


@router.delete("/digital-humans/{human_id}")
async def delete_human(human_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    result = await db.execute(
        select(DigitalHumanModel).where(
            DigitalHumanModel.id == human_id, DigitalHumanModel.user_id == user.id, DigitalHumanModel.scope == "private", DigitalHumanModel.deleted_at.is_(None)
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404, "私有角色不存在")
    item.deleted_at = utcnow()
    now = item.deleted_at
    await db.execute(update(ProjectCastModel).where(ProjectCastModel.digital_human_id == human_id, ProjectCastModel.deleted_at.is_(None)).values(deleted_at=now))
    await db.execute(
        update(StoryboardLineCastModel).where(StoryboardLineCastModel.digital_human_id == human_id, StoryboardLineCastModel.deleted_at.is_(None)).values(deleted_at=now)
    )
    await db.commit()
    return {"ok": True}


@router.put("/tasks/{task_id}/cast")
async def replace_cast(task_id: str, payload: CastUpdate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    task = await owned_task(db, user.id, task_id)
    await db.refresh(task, with_for_update=True)
    ids = list(dict.fromkeys(payload.digital_human_ids))
    visible = await visible_humans(db, user.id, ids) if ids else []
    if {item.id for item in visible} != set(ids):
        raise HTTPException(422, "包含不可用角色")
    old = {
        item.digital_human_id: item
        for item in (await db.scalars(select(ProjectCastModel).where(ProjectCastModel.project_task_id == task_id, ProjectCastModel.deleted_at.is_(None)))).all()
    }
    removed = old.keys() - set(ids)
    if removed:
        now = utcnow()
        for human_id in removed:
            old[human_id].deleted_at = now
        lines = select(StoryboardLineModel.id).where(StoryboardLineModel.project_task_id == task_id, StoryboardLineModel.deleted_at.is_(None))
        await db.execute(
            update(StoryboardLineCastModel)
            .where(StoryboardLineCastModel.storyboard_line_id.in_(lines), StoryboardLineCastModel.digital_human_id.in_(removed), StoryboardLineCastModel.deleted_at.is_(None))
            .values(deleted_at=now)
        )
    for index, human_id in enumerate(ids):
        if human_id in old:
            old[human_id].sort_order = index
        else:
            db.add(ProjectCastModel(id=uid("cast"), project_task_id=task_id, digital_human_id=human_id, sort_order=index))
    await db.commit()
    return {"cast": ids}


@router.post("/tasks/{task_id}/storyboard/lines", status_code=201)
async def create_line(task_id: str, payload: StoryboardLineCreate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    task = await owned_task(db, user.id, task_id)
    from .task_video_model import lock_video_task

    await lock_video_task(db, task_id)
    await db.refresh(task)
    count = await db.scalar(select(func.count()).select_from(StoryboardLineModel).where(StoryboardLineModel.project_task_id == task_id, StoryboardLineModel.deleted_at.is_(None)))
    if count >= PROJECT_TASK_MAX_VIDEOS:
        raise HTTPException(409, f"每个子项目最多可创建 {PROJECT_TASK_MAX_VIDEOS} 条视频")
    if payload.source == "creative":
        if payload.shot_type != "creative" or not payload.original_prompt.strip() or not payload.optimized_prompt.strip():
            raise HTTPException(422, "创意分镜必须包含原始提示词和优化提示词")
        if payload.digital_human_ids:
            raise HTTPException(422, "创意分镜不使用项目人物引用")
    if any(not is_user_owned_tos_url(str(item.get("url") or ""), user.id) for item in payload.reference_media):
        raise HTTPException(422, "分镜参考素材必须属于当前用户")
    if payload.optimization_task_id:
        optimization = await db.get(PromptOptimizationTaskModel, payload.optimization_task_id)
        if not optimization or optimization.user_id != user.id or optimization.deleted_at is not None:
            raise HTTPException(422, "提示词优化任务不存在或不属于当前用户")
    visible = await visible_humans(db, user.id, payload.digital_human_ids)
    if len({item.id for item in visible}) != len(set(payload.digital_human_ids)):
        raise HTTPException(422, "包含不可用角色")
    data = payload.model_dump(exclude={"digital_human_ids"})
    if payload.source != "creative":
        data["shot_options"] = {**((task.storyboard_config or {}).get("videoModelDefaults") or {}), **data.get("shot_options", {})}
    line = StoryboardLineModel(id=uid("line"), project_task_id=task_id, sort_order=count, generation_status="succeeded", generated_at=utcnow(), **data)
    db.add(line)
    await db.flush()
    for index, human_id in enumerate(payload.digital_human_ids):
        db.add(StoryboardLineCastModel(id=uid("linecast"), storyboard_line_id=line.id, digital_human_id=human_id, sort_order=index))
    await db.commit()
    return await line_json(db, line, payload.digital_human_ids)


@router.patch("/storyboard-lines/{line_id}")
async def update_line(line_id: str, payload: StoryboardLineUpdate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    line = await owned_line(db, user.id, line_id)
    if payload.reference_media is not None:
        if any(not is_user_owned_tos_url(str(item.get("url") or ""), user.id) for item in payload.reference_media):
            raise HTTPException(422, "创意分镜参考素材必须属于当前用户")
    if payload.optimization_task_id is not None:
        optimization = await db.get(PromptOptimizationTaskModel, payload.optimization_task_id)
        if not optimization or optimization.user_id != user.id or optimization.deleted_at is not None:
            raise HTTPException(422, "提示词优化任务不存在或不属于当前用户")
    data = payload.model_dump(exclude_unset=True, exclude={"digital_human_ids"})
    for key, value in data.items():
        setattr(line, key, value)
    # A manual replacement resolves a failed prompt, while retaining its job history.
    if line.generation_status == "failed" and {"scene_prompt", "shot_prompt"}.intersection(data) and (line.scene_prompt or "").strip() and (line.shot_prompt or "").strip():
        line.generation_status, line.generation_error = "succeeded", None
        line.generated_at = utcnow()
    if payload.digital_human_ids is not None:
        visible = await visible_humans(db, user.id, payload.digital_human_ids)
        if len({item.id for item in visible}) != len(set(payload.digital_human_ids)):
            raise HTTPException(422, "包含不可用角色")
        old = list(
            (await db.execute(select(StoryboardLineCastModel).where(StoryboardLineCastModel.storyboard_line_id == line.id, StoryboardLineCastModel.deleted_at.is_(None))))
            .scalars()
            .all()
        )
        for item in old:
            item.deleted_at = utcnow()
        for index, human_id in enumerate(payload.digital_human_ids):
            db.add(StoryboardLineCastModel(id=uid("linecast"), storyboard_line_id=line.id, digital_human_id=human_id, sort_order=index))
    await db.commit()
    return await line_json(db, line, payload.digital_human_ids or [])


@router.put("/storyboard-lines/{line_id}/current-shot/{asset_id}")
async def select_current_shot(line_id: str, asset_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    # 与导出受理串行化，确保确认保存后的导出使用同一选用版本。
    await db.execute(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    line = await owned_line(db, user.id, line_id)
    await db.execute(select(StoryboardLineModel.id).where(StoryboardLineModel.id == line.id).with_for_update())
    asset = await db.scalar(
        select(ShotAssetModel).where(
            ShotAssetModel.id == asset_id,
            ShotAssetModel.storyboard_line_id == line.id,
            ShotAssetModel.deleted_at.is_(None),
            ShotAssetModel.status == "ready",
        )
    )
    if not asset or not asset.video_url:
        raise HTTPException(404, "可选用的视频不存在")
    await db.execute(
        update(ShotAssetModel)
        .where(
            ShotAssetModel.storyboard_line_id == line.id,
            ShotAssetModel.deleted_at.is_(None),
        )
        .values(is_current=ShotAssetModel.id == asset.id)
    )
    await db.commit()
    return {"lineId": line.id, "assetId": asset.id}


@router.delete("/storyboard-lines/{line_id}")
async def delete_line(line_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    line = await owned_line(db, user.id, line_id)
    now = utcnow()
    line.deleted_at = now
    for model in (StoryboardLineCastModel, SceneAssetModel, ShotAssetModel, VoiceAssetModel):
        await db.execute(update(model).where(model.storyboard_line_id == line.id, model.deleted_at.is_(None)).values(deleted_at=now))
    await db.execute(update(GenerationJobModel).where(GenerationJobModel.storyboard_line_id == line.id, GenerationJobModel.deleted_at.is_(None)).values(deleted_at=now))
    await db.commit()
    return {"ok": True}


@router.post("/tasks/{task_id}/storyboard/reorder")
async def reorder_lines(task_id: str, payload: ReorderLines, user: CurrentUser, db: AsyncSession = Db) -> dict:
    await owned_task(db, user.id, task_id)
    lines = list((await db.execute(select(StoryboardLineModel).where(StoryboardLineModel.project_task_id == task_id, StoryboardLineModel.deleted_at.is_(None)))).scalars().all())
    if {line.id for line in lines} != set(payload.line_ids):
        raise HTTPException(422, "分镜列表不完整或包含其他任务的分镜")
    by_id = {line.id: line for line in lines}
    for index, line_id in enumerate(payload.line_ids):
        by_id[line_id].sort_order = index
    await db.commit()
    return {"ok": True}


def _storyboard_error_summary(error: str | None) -> str | None:
    if not error:
        return None
    lowered = error.lower()
    if "deadlock detected" in lowered or "deadlockdetectederror" in lowered:
        return "系统并发写入冲突，可重新生成"
    if "timeout" in lowered or "timed out" in lowered or "超时" in error:
        return "生成超时，可重新生成"
    return "提示词生成失败，请查看详情"


def _line_json_from_assets(
    line: StoryboardLineModel,
    cast: list[str],
    scenes: list[SceneAssetModel],
    shots: list[ShotAssetModel],
    voices: list[VoiceAssetModel],
    *,
    include_history: bool = True,
    asset_counts: dict[str, int] | None = None,
    job_elapsed_seconds: dict[str, float | None] | None = None,
    prompt_job: GenerationJobModel | None = None,
) -> dict:
    """组装单行脚本 JSON（纯函数，资产由调用方预取）。

    include_history=False 时每类资产只回传当前选用项并附历史版本计数（P2 响应裁剪；
    完整历史经 GET /tasks/{task_id}/storyboard-lines/{line_id} 按需获取）。
    """
    scene_items = [{"id": a.id, "imageUrl": a.image_thumbnail_url or a.image_url, "originalImageUrl": a.image_url, "isCurrent": a.is_current} for a in scenes]
    shot_items = [
        {
            "id": a.id,
            "coverUrl": a.cover_thumbnail_url or a.cover_url,
            "originalCoverUrl": a.cover_url,
            "videoUrl": a.video_url,
            "generationJobId": a.generation_job_id,
            "generationElapsedSeconds": (job_elapsed_seconds or {}).get(a.generation_job_id) if a.generation_job_id else None,
            "model": a.model_code,
            "duration": a.duration,
            "resolution": a.resolution,
            "requestedResolution": a.requested_resolution,
            "providerResolution": a.provider_resolution,
            "actualWidth": a.actual_width,
            "actualHeight": a.actual_height,
            "fps": a.fps,
            "codec": a.codec,
            "actualDuration": a.actual_duration,
            "fileSize": a.file_size,
            "ratio": a.ratio,
            "isCurrent": a.is_current,
        }
        for a in shots
    ]
    voice_items = [{"id": a.id, "url": a.audio_url, "duration": a.duration, "isCurrent": a.is_current} for a in voices]
    payload = {
        "id": line.id,
        "source": line.source,
        "shotType": line.shot_type,
        "plannedDuration": line.planned_duration,
        "lyrics": line.lyrics,
        "lyricsZh": line.lyrics_zh,
        "start": line.start_time,
        "end": line.end_time,
        "scenePrompt": line.scene_prompt,
        "shotPrompt": line.shot_prompt,
        "originalPrompt": line.original_prompt,
        "optimizedPrompt": line.optimized_prompt,
        "referenceMedia": line.reference_media,
        "optimizerProvider": line.optimizer_provider,
        "optimizationTaskId": line.optimization_task_id,
        "shotOptions": line.shot_options,
        "generationStatus": line.generation_status,
        "generationError": line.generation_error,
        "generationErrorSummary": _storyboard_error_summary(line.generation_error),
        "generationJobId": prompt_job.id if prompt_job else None,
        "generationStartedAt": prompt_job.created_at.isoformat() if prompt_job else None,
        "generationFailedAt": prompt_job.finished_at.isoformat() if prompt_job and prompt_job.finished_at else None,
        "generationAttempt": line.generation_attempt,
        "generatedAt": line.generated_at.isoformat() if line.generated_at else None,
        "digitalHumanIds": cast,
        "sceneAssets": scene_items,
        "shotAssets": shot_items,
        "voiceAssets": voice_items,
    }
    if not include_history:
        payload["sceneAssets"] = [item for item in scene_items if item["isCurrent"]]
        payload["shotAssets"] = [item for item in shot_items if item["isCurrent"]]
        payload["voiceAssets"] = [item for item in voice_items if item["isCurrent"]]
        payload["sceneAssetCount"] = (asset_counts or {}).get("scene", len(scenes))
        payload["shotAssetCount"] = (asset_counts or {}).get("shot", len(shots))
        payload["voiceAssetCount"] = (asset_counts or {}).get("voice", len(voices))
    return payload


async def line_json(db: AsyncSession, line: StoryboardLineModel, cast: list[str]) -> dict:
    scenes = list(
        (await db.execute(select(SceneAssetModel).where(SceneAssetModel.storyboard_line_id == line.id, SceneAssetModel.deleted_at.is_(None)).order_by(SceneAssetModel.created_at)))
        .scalars()
        .all()
    )
    shots = list(
        (await db.execute(select(ShotAssetModel).where(ShotAssetModel.storyboard_line_id == line.id, ShotAssetModel.deleted_at.is_(None)).order_by(ShotAssetModel.created_at)))
        .scalars()
        .all()
    )
    voices = list(
        (await db.execute(select(VoiceAssetModel).where(VoiceAssetModel.storyboard_line_id == line.id, VoiceAssetModel.deleted_at.is_(None)).order_by(VoiceAssetModel.created_at)))
        .scalars()
        .all()
    )
    job_ids = {asset.generation_job_id for asset in shots if asset.generation_job_id}
    generation_jobs = list((await db.execute(select(GenerationJobModel).where(GenerationJobModel.id.in_(job_ids)))).scalars().all()) if job_ids else []
    job_elapsed = {
        job.id: generation_elapsed_seconds(
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )
        for job in generation_jobs
    }
    prompt_job = (
        await db.execute(
            select(GenerationJobModel)
            .where(
                GenerationJobModel.storyboard_line_id == line.id,
                GenerationJobModel.kind == "storyboard_line",
                GenerationJobModel.deleted_at.is_(None),
            )
            .order_by(GenerationJobModel.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return _line_json_from_assets(line, cast, scenes, shots, voices, job_elapsed_seconds=job_elapsed, prompt_job=prompt_job)


@router.get("/tasks/{task_id}/storyboard-lines/{line_id}")
async def get_storyboard_line(task_id: str, line_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    """单行全量（含完整资产历史）：生成落定后的增量合并 / 详情弹窗懒加载历史版本（P2）。"""
    task = await owned_task(db, user.id, task_id)
    line = await owned_line(db, user.id, line_id)
    if line.project_task_id != task.id:
        raise HTTPException(422, "分镜不属于指定子项目")
    line_cast = list(
        (
            await db.execute(
                select(StoryboardLineCastModel)
                .where(StoryboardLineCastModel.storyboard_line_id == line.id, StoryboardLineCastModel.deleted_at.is_(None))
                .order_by(StoryboardLineCastModel.sort_order)
            )
        )
        .scalars()
        .all()
    )
    return await line_json(db, line, [item.digital_human_id for item in line_cast])


async def _refresh_storyboard_status(db: AsyncSession, task: ProjectTaskModel, *, lock_task: bool = True) -> None:
    # 多条提示词可同时完成；仅串行化最终状态汇总，避免旧快照晚提交把 ready 覆盖回 generating。
    if lock_task:
        await db.execute(select(ProjectTaskModel.id).where(ProjectTaskModel.id == task.id).with_for_update())
    statuses = set(
        (await db.execute(select(StoryboardLineModel.generation_status).distinct().where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None))))
        .scalars()
        .all()
    )
    if statuses & {"pending", "running"}:
        task.status = "generating"
    elif statuses == {"succeeded"}:
        task.status = "ready"
    elif {"succeeded", "failed"} <= statuses:
        task.status = "partial"
    elif statuses == {"failed"}:
        task.status = "failed"
    else:
        task.status = "generating"


def _compact_storyboard_line_context(task: ProjectTaskModel, lines: list[StoryboardLineModel], line: StoryboardLineModel) -> dict[str, Any]:
    """逐镜模型只接收当前场景与相邻镜头，避免每一镜重复发送整部 story bible。"""
    config = dict(task.storyboard_config or {})
    bible = dict(config.get("storyBible") or {})
    shots = list(bible.get("shots") or [])
    scene_plan = list(bible.get("scenePlan") or [])
    current_outline = dict(line.shot_options or {})
    scene_index = current_outline.get("sceneIndex")
    current_scene = next((item for item in scene_plan if item.get("sceneIndex") == scene_index), None)
    position = next((index for index, item in enumerate(lines) if item.id == line.id), 0)
    start, end = max(0, position - 2), min(len(lines), position + 3)

    def compact_shot(item: dict[str, Any]) -> dict[str, Any]:
        return {
            key: item.get(key)
            for key in (
                "index",
                "shotType",
                "intent",
                "characterAction",
                "emotionalFocus",
                "cameraPurpose",
                "sceneIndex",
                "locationId",
                "requiredCharacterIds",
                "wardrobeByCharacter",
            )
            if item.get(key) not in (None, "", [], {})
        }

    timeline = [{"index": item.sort_order, "lyrics": item.lyrics, "start": item.start_time, "end": item.end_time} for item in lines[start:end]]
    return {
        "songId": config.get("songId"),
        "songEmotion": config.get("songEmotion"),
        "globalVisual": bible.get("globalVisual"),
        "currentScene": current_scene,
        "continuity": {
            "visual": bible.get("visualContinuity"),
            "character": bible.get("characterPolicy"),
            "technical": bible.get("technicalPolicy"),
        },
        "timelineWindow": timeline,
        "shotWindow": [compact_shot(dict(item)) for item in shots[start:end]],
        "overallRequirement": task.extra_requirement,
    }


async def _running_line_count(db: AsyncSession, user_id: str) -> int:
    return int(
        (
            await db.execute(
                select(func.count(StoryboardLineModel.id))
                .join(ProjectTaskModel, StoryboardLineModel.project_task_id == ProjectTaskModel.id)
                .join(ProjectModel, ProjectTaskModel.project_id == ProjectModel.id)
                .where(
                    ProjectModel.user_id == user_id,
                    ProjectModel.deleted_at.is_(None),
                    ProjectTaskModel.deleted_at.is_(None),
                    StoryboardLineModel.deleted_at.is_(None),
                    StoryboardLineModel.generation_status == "running",
                )
            )
        ).scalar_one()
    )


async def _enqueue_storyboard_line(db, task, line, lines, force, user, *, prepaid_selection: dict | None = None):
    if task.storyboard_type == "ass" and (line.shot_options or {}).get("outlineStatus") in {"pending", "failed"}:
        raise HTTPException(422, "该分镜所在场景段尚未生成大纲，请先生成分镜大纲")
    if line.generation_status == "running":
        raise HTTPException(409, "该分镜正在生成")
    # 单账号并行上限：统计该用户全部子项目中处于 running 的提示词生成行数，达到 100 拒绝受理
    line_cast = list(
        (
            await db.execute(
                select(StoryboardLineCastModel)
                .where(StoryboardLineCastModel.storyboard_line_id == line.id, StoryboardLineCastModel.deleted_at.is_(None))
                .order_by(StoryboardLineCastModel.sort_order)
            )
        )
        .scalars()
        .all()
    )
    planned_role_ids = [item.digital_human_id for item in line_cast]
    # 大纲已经固定本镜出演人物，逐镜生成不再发送整部片的全部阵容。
    allowed_ids = planned_role_ids
    human_models = list(
        (await db.execute(select(DigitalHumanModel).where(DigitalHumanModel.id.in_(allowed_ids) if allowed_ids else False, DigitalHumanModel.deleted_at.is_(None)))).scalars().all()
    )
    human_by_id = {item.id: item for item in human_models}
    allowed_humans = [_identity_only_human(human) for human_id in allowed_ids if (human := human_by_id.get(human_id))]
    current = {
        "id": line.id,
        "index": line.sort_order,
        "lyrics": line.lyrics,
        "start": line.start_time,
        "end": line.end_time,
        "shotType": line.shot_type,
        "plannedDuration": line.planned_duration,
        "plannedDigitalHumanIds": planned_role_ids,
        "outline": line.shot_options,
    }
    full_context = _compact_storyboard_line_context(task, lines, line)
    context_hash = hashlib.sha256(
        json.dumps(
            {
                "promptVersion": PROMPT_VERSION,
                "schemaVersion": SCHEMA_VERSION,
                "storyBibleVersion": STORY_BIBLE_VERSION,
                "model": settings.llm_model,
                "temperature": 0.2,
                "current": current,
                "full": full_context,
                "cast": allowed_humans,
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode()
    ).hexdigest()
    if not force and line.generation_status == "succeeded" and line.prompt_context_hash == context_hash:
        return await line_json(db, line, [item.digital_human_id for item in line_cast])
    if prepaid_selection is None:
        await consume_daily_quota(db, user_id=user.id, category="chat", commit=False)
    line.generation_status, line.generation_error = "running", None
    line.generation_attempt += 1
    queued = await jobs.enqueue(
        db,
        "storyboard_line",
        {
            "source": task.storyboard_type,
            "current": current,
            "full_context": full_context,
            "allowed_humans": allowed_humans,
            "context_hash": context_hash,
            "_provider": "internal",
            **({"_managedStoryboard": True} if prepaid_selection is not None else {}),
        },
        user_id=user.id,
        project_id=task.project_id,
        project_task_id=task.id,
        storyboard_line_id=line.id,
        text_model_selection=prepaid_selection,
    )
    queued.idempotency_key = f"storyboard:{line.id}:{context_hash}"
    persisted_job = await db.get(GenerationJobModel, queued.id)
    if persisted_job:
        persisted_job.attempt = line.generation_attempt
        persisted_job.idempotency_key = queued.idempotency_key
    return queued


async def _finish_storyboard_submission(db, user, queued):
    if isinstance(queued, dict):
        return queued
    if settings.job_execution_mode == "worker":
        await jobs.dispatch(queued, run_storyboard_job)
        return queued.public()
    # 本地 inline 也通过同一持久化 runner 执行，保证两种模式拥有一致的落库和恢复语义。
    await jobs.run_claimed(queued, run_storyboard_job)
    if queued.status != "succeeded":
        raise HTTPException(502, f"单条分镜生成失败：{queued.error}")
    fresh = await owned_line(db, user.id, queued.storyboard_line_id)
    await db.refresh(fresh)
    response = await line_json(db, fresh, list((queued.result or {}).get("digitalHumanIds") or ((queued.request or {}).get("current") or {}).get("plannedDigitalHumanIds") or []))
    await db.commit()  # Release the read transaction before the next inline batch item calls a model.
    normalized = normalize_usage((queued.result or {}).get("usage"))
    response["usage"] = {key: normalized[key] for key in ("inputTokens", "outputTokens", "cachedInputTokens", "totalTokens")}
    return response


async def _submit_storyboard_lines(db, task_id, line_ids, force, user, *, batch=False):
    # Serialize a user's admission across single and batch endpoints. Lock before loading snapshots.
    await db.execute(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    task = await owned_task(db, user.id, task_id)
    lines = list(
        (
            await db.execute(
                select(StoryboardLineModel).where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None)).order_by(StoryboardLineModel.sort_order)
            )
        )
        .scalars()
        .all()
    )
    by_id = {line.id: line for line in lines}
    if any(line_id not in by_id for line_id in line_ids):
        raise HTTPException(404, "分镜不存在或不属于指定子项目")
    if await db.scalar(
        pending_outlines()
        .with_only_columns(GenerationJobModel.id)
        .where(GenerationJobModel.project_task_id == task_id, GenerationJobModel.user_id == user.id, GenerationJobModel.status.in_(("queued", "running", "succeeded")))
        .limit(1)
    ):
        raise HTTPException(409, "后台正在提交本组初次提示词，请等待当前批次完成")
    if await _running_line_count(db, user.id) + len(line_ids) > PROMPT_ADMISSION_LIMIT:
        raise HTTPException(429, "同时进行的提示词生成已达上限（100 条），请等待部分完成后再试")
    accepted = [await _enqueue_storyboard_line(db, task, by_id[line_id], lines, force, user) for line_id in line_ids]
    await db.commit()
    results = []
    for item in accepted:
        try:
            results.append(await _finish_storyboard_submission(db, user, item))
        except HTTPException:
            if not batch or not isinstance(item, Job):
                raise
            results.append(item.public())
    return results


@router.post("/tasks/{task_id}/storyboard-lines/{line_id}/generate", dependencies=[Depends(require_generation_attribution)])
async def generate_one_storyboard_line(task_id: str, line_id: str, payload: StoryboardLineGenerate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    return (await _submit_storyboard_lines(db, task_id, [line_id], payload.force, user))[0]


@router.post("/tasks/{task_id}/storyboard-lines/generate-batch", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def generate_storyboard_lines_batch(task_id: str, payload: StoryboardLinesBatchGenerate, user: CurrentUser, db: AsyncSession = Db) -> dict:
    line_ids = list(dict.fromkeys(payload.line_ids))
    if not line_ids:
        raise HTTPException(422, "至少选择一条分镜")
    results = await _submit_storyboard_lines(db, task_id, line_ids, payload.force, user, batch=True)
    return {"taskId": task_id, "jobs": [{**row, "storyboard_line_id": line_id} for row, line_id in zip(results, line_ids)], "count": len(results)}


@router.post("/tasks/{task_id}/storyboard/retry-failed", dependencies=[Depends(require_generation_attribution)])
async def reset_failed_storyboard_lines(task_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    task = await owned_task(db, user.id, task_id)
    failed = list(
        (
            await db.execute(
                select(StoryboardLineModel).where(
                    StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.generation_status == "failed", StoryboardLineModel.deleted_at.is_(None)
                )
            )
        )
        .scalars()
        .all()
    )
    for line in failed:
        line.generation_status, line.generation_error = "pending", None
    task.status = "generating"
    await db.commit()
    return {"ok": True, "lineIds": [line.id for line in failed]}


@router.get("/token-usage")
async def list_token_usage(user: CurrentUser, project_task_id: str | None = None, db: AsyncSession = Db, offset: int = 0, limit: int = 100) -> dict:
    filters = [TokenUsageModel.user_id == user.id, TokenUsageModel.deleted_at.is_(None)]
    if project_task_id:
        await owned_task(db, user.id, project_task_id)
        filters.append(TokenUsageModel.project_task_id == project_task_id)
    totals = (
        await db.execute(
            select(
                func.sum(TokenUsageModel.input_tokens),
                func.sum(TokenUsageModel.output_tokens),
                func.sum(TokenUsageModel.cached_input_tokens),
                func.sum(TokenUsageModel.total_tokens),
                func.count(),
            ).where(*filters)
        )
    ).one()
    query = select(TokenUsageModel).where(*filters).order_by(TokenUsageModel.created_at, TokenUsageModel.id).offset(max(0, offset)).limit(max(1, min(limit, 500)))
    items = (await db.scalars(query)).all()
    return {
        "summary": dict(zip(("inputTokens", "outputTokens", "cachedInputTokens", "totalTokens", "calls"), (int(value or 0) for value in totals))),
        "records": [
            {
                "id": item.id,
                "operation": item.operation,
                "provider": item.provider,
                "model": item.model,
                "requestId": item.request_id,
                "projectId": item.project_id,
                "projectTaskId": item.project_task_id,
                "storyboardLineId": item.storyboard_line_id,
                "generationJobId": item.generation_job_id,
                "chatSessionId": item.chat_session_id,
                "inputTokens": item.input_tokens,
                "outputTokens": item.output_tokens,
                "cachedInputTokens": item.cached_input_tokens,
                "totalTokens": item.total_tokens,
                "createdAt": item.created_at.isoformat(),
            }
            for item in items
        ],
    }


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
                lines = list(
                    (
                        await session.execute(
                            select(StoryboardLineModel)
                            .where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None))
                            .order_by(StoryboardLineModel.sort_order)
                        )
                    )
                    .scalars()
                    .all()
                )
                shot_assets = list(
                    (
                        await session.execute(
                            select(ShotAssetModel)
                            .where(ShotAssetModel.storyboard_line_id.in_([line.id for line in lines]) if lines else False, ShotAssetModel.deleted_at.is_(None))
                            .order_by(ShotAssetModel.created_at)
                        )
                    )
                    .scalars()
                    .all()
                )
                task_cast_ids = list(
                    (
                        await session.execute(
                            select(ProjectCastModel.digital_human_id)
                            .where(ProjectCastModel.project_task_id == task.id, ProjectCastModel.deleted_at.is_(None))
                            .order_by(ProjectCastModel.sort_order)
                        )
                    )
                    .scalars()
                    .all()
                )
                line_cast_ids = list(
                    (
                        await session.execute(
                            select(StoryboardLineCastModel.digital_human_id)
                            .where(
                                StoryboardLineCastModel.storyboard_line_id.in_([line.id for line in lines]) if lines else False,
                                StoryboardLineCastModel.deleted_at.is_(None),
                            )
                            .order_by(StoryboardLineCastModel.sort_order)
                        )
                    )
                    .scalars()
                    .all()
                )
                human_ids = list(dict.fromkeys([*task_cast_ids, *line_cast_ids]))
                humans_by_id = {
                    human.id: human
                    for human in (
                        (
                            await session.execute(
                                select(DigitalHumanModel).where(
                                    DigitalHumanModel.id.in_(human_ids) if human_ids else False,
                                    DigitalHumanModel.deleted_at.is_(None),
                                    or_(DigitalHumanModel.scope == "system", DigitalHumanModel.user_id == project.user_id),
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                }
                project_name, task_title, overall_prompt = project.name, task.title, task.overall_prompt
                line_values = [
                    {"id": line.id, "lyrics": line.lyrics, "shot_type": line.shot_type, "scene_prompt": line.scene_prompt, "shot_prompt": line.shot_prompt} for line in lines
                ]
                asset_values = [
                    {"id": asset.id, "line_id": asset.storyboard_line_id, "video_url": asset.video_url, "is_current": asset.is_current, "file_size": asset.file_size}
                    for asset in shot_assets
                ]
                human_values = [
                    {
                        "id": human.id,
                        "name": human.name,
                        "asset_code": human.asset_code,
                        "avatar_url": human.avatar_url,
                        "file_size": human.avatar_file_size,
                        "scope": human.scope,
                    }
                    for human_id in human_ids
                    if (human := humans_by_id.get(human_id)) and human.avatar_url
                ]
            for human in human_values:
                if human["scope"] == "private" and human["file_size"] is None:
                    size = await _try_portrait_file_size(human["avatar_url"], job.user_id)
                    if size is not None:
                        human["file_size"] = size
                        async with session_factory() as session:
                            await session.execute(
                                update(DigitalHumanModel)
                                .where(
                                    DigitalHumanModel.id == human["id"],
                                    DigitalHumanModel.user_id == job.user_id,
                                    DigitalHumanModel.scope == "private",
                                    DigitalHumanModel.deleted_at.is_(None),
                                    DigitalHumanModel.avatar_url == human["avatar_url"],
                                    DigitalHumanModel.avatar_file_size.is_(None),
                                )
                                .values(avatar_file_size=size)
                            )
                            await session.commit()
            # 每镜只导出当前选中版（is_current）；无当前版的行回退到最新一版（asset_values 按创建时间升序，后者覆盖前者）
            current_by_line: dict[str, dict] = {}
            for asset in asset_values:
                if not asset["video_url"]:
                    continue
                existing = current_by_line.get(asset["line_id"])
                if not existing or asset["is_current"] or not existing["is_current"]:
                    current_by_line[asset["line_id"]] = asset
            downloads: list[dict] = []
            for index, line in enumerate(line_values, start=1):
                asset = current_by_line.get(line["id"])
                if asset:
                    downloads.append({"url": asset["video_url"], "arcname": f"videos/{index:02d}.mp4", "bytes": asset["file_size"]})
            human_filenames: list[tuple[dict, str]] = []
            for index, human in enumerate(human_values, start=1):
                source_suffix = Path(urlsplit(human["avatar_url"]).path).suffix.lower()
                suffix = source_suffix if source_suffix in {".jpg", ".jpeg", ".png", ".webp"} else ".jpg"
                filename = f"{index:02d}-{human['asset_code'] or human['id']}{suffix}"
                human_filenames.append((human, filename))
                downloads.append({"url": human["avatar_url"], "arcname": f"characters/{filename}", "bytes": human["file_size"]})
            total_assets = len(downloads)
            await _set_export_progress(export_id, job, 5, "正在整理视频脚本与素材", total_assets=total_assets)
            markdown = [f"# {project_name} · {task_title}", "", "## 整体提示词", "", overall_prompt or "（未填写）", "", "## 分镜提示词", ""]
            for index, line in enumerate(line_values, start=1):
                markdown.extend(
                    [
                        f"### {index:02d}. {line['lyrics'] or line['shot_type'] or '分镜'}",
                        "",
                        f"- 场景：{line['scene_prompt']}",
                        f"- 镜头：{line['shot_prompt']}",
                        "",
                    ]
                )
            if human_filenames:
                markdown.extend(["## 人物素材", ""])
            for human, filename in human_filenames:
                markdown.extend([f"- {human['name']}：`characters/{filename}`", ""])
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
                    "\n".join(markdown),
                    report_assets,
                    report_finishing,
                )
            else:
                processed_assets = processed_bytes = known_total_bytes = 0
                last_progress = 5
                with tempfile.TemporaryDirectory(prefix=f"mvagent-export-{export_id}-") as temporary_directory:
                    temporary_path = Path(temporary_directory)
                    space = ExportSpace(temporary_path)
                    archive_path = temporary_path / f"{export_id}.zip"
                    # 并发下载到临时目录，完成后按清单顺序写入 ZIP，保证包内镜序稳定。
                    # 共用 AsyncClient 复用 TLS/HTTP 连接；文件仍流式落盘，提升并发不会线性放大内存。
                    in_flight: dict[int, float] = {}
                    download_slots = asyncio.Semaphore(settings.export_download_concurrency)

                    async def download_one(position: int, item: dict) -> None:
                        nonlocal processed_assets, processed_bytes, known_total_bytes, last_progress
                        target = temporary_path / f"dl-{position:04d}"

                        async def on_download(current: int, declared: int | None) -> None:
                            nonlocal last_progress
                            space.download(position, current, declared)
                            in_flight[position] = current / declared if declared else 0.0
                            progress = 5 + int(65 * (processed_assets + sum(in_flight.values())) / max(1, total_assets))
                            if progress > last_progress:
                                last_progress = progress
                                await _set_export_progress(
                                    export_id,
                                    job,
                                    progress,
                                    f"正在下载素材 {processed_assets + 1}/{total_assets}",
                                    processed_assets=processed_assets,
                                    processed_bytes=processed_bytes + current,
                                    total_bytes=known_total_bytes + (declared or 0),
                                )

                        async with download_slots:
                            for attempt in range(3):
                                try:
                                    _, _, size = await download_public_url_to_path(
                                        item["url"],
                                        target,
                                        progress_callback=on_download,
                                        client=download_client,
                                    )
                                    break
                                except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                                    target.unlink(missing_ok=True)
                                    in_flight.pop(position, None)
                                    if attempt == 2:
                                        raise
                                    await asyncio.sleep(0.5 * (2**attempt))
                        in_flight.pop(position, None)
                        item["path"] = target
                        processed_assets += 1
                        processed_bytes += size
                        known_total_bytes += size
                        progress = 5 + int(65 * processed_assets / max(1, total_assets))
                        last_progress = max(last_progress, progress)
                        await _set_export_progress(
                            export_id,
                            job,
                            progress,
                            f"已下载 {processed_assets}/{total_assets} 个素材",
                            processed_assets=processed_assets,
                            processed_bytes=processed_bytes,
                            total_bytes=known_total_bytes,
                        )

                    limits = httpx.Limits(
                        max_connections=settings.export_download_concurrency,
                        max_keepalive_connections=settings.export_download_concurrency,
                    )
                    async with httpx.AsyncClient(timeout=180, follow_redirects=False, limits=limits) as download_client:
                        async with asyncio.TaskGroup() as group:
                            for position, item in enumerate(downloads):
                                group.create_task(download_one(position, item))
                    # 打包 70–85%：按清单顺序写入（videos/01.mp4… 与镜序一致）
                    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_STORED, allowZip64=True) as bundle:
                        for written, item in enumerate(downloads, start=1):
                            if item["path"].stat().st_size > space.output_limit(bundle.fp.tell()):
                                raise ValueError("素材包超过服务器临时空间限额")
                            await asyncio.to_thread(bundle.write, item["path"], item["arcname"])
                            item["path"].unlink(missing_ok=True)
                            space.inputs.pop(written - 1, None)
                            progress = 70 + int(15 * written / max(1, total_assets))
                            if progress > last_progress:
                                last_progress = progress
                                await _set_export_progress(
                                    export_id,
                                    job,
                                    progress,
                                    f"正在打包素材 {written}/{total_assets}",
                                    processed_assets=processed_assets,
                                    processed_bytes=processed_bytes,
                                    total_bytes=known_total_bytes,
                                )
                        bundle.writestr("prompts.md", "\n".join(markdown).encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
                    archive_size = archive_path.stat().st_size
                    await _set_export_progress(export_id, job, 85, "正在上传压缩包", archive_size=archive_size)
                    # 上传 85–99%：TOS data_transfer_listener 在 worker 线程回报字节数，主协程轮询折算进度
                    upload_state = {"consumed": 0}

                    def on_upload(consumed: int, _total: int) -> None:
                        upload_state["consumed"] = consumed

                    upload_task = asyncio.create_task(
                        get_storage().put_file(
                            safe_key(f"users/{job.user_id}/exports/{job.project_task_id}", f"{export_id}.zip"),
                            archive_path,
                            "application/zip",
                            progress_callback=on_upload,
                        )
                    )
                    while not upload_task.done():
                        await asyncio.sleep(1.5)
                        fraction = min(1.0, upload_state["consumed"] / max(1, archive_size))
                        progress = 85 + int(14 * fraction)
                        if progress > last_progress:
                            last_progress = progress
                            await _set_export_progress(
                                export_id,
                                job,
                                progress,
                                "正在上传压缩包",
                                archive_size=archive_size,
                            )
                    archive_url = await upload_task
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


async def check_material_export_queue(db: AsyncSession, user_id: str, incoming: int = 1) -> None:
    waiting = (
        select(func.count())
        .select_from(MaterialExportModel)
        .where(
            MaterialExportModel.user_id == user_id,
            MaterialExportModel.export_kind.in_(("materials", "project_materials")),
            MaterialExportModel.deleted_at.is_(None),
            MaterialExportModel.status == "queued",
        )
    )
    if settings.job_execution_mode == "worker":
        # The claim commits before the worker builds the manifest and publishes export progress.
        waiting = waiting.join(GenerationJobModel, GenerationJobModel.id == MaterialExportModel.generation_job_id).where(
            GenerationJobModel.status == "queued", GenerationJobModel.deleted_at.is_(None)
        )
    if await db.scalar(waiting) + incoming > max(settings.export_per_user_queue_limit, incoming):
        raise HTTPException(429, f"每个用户最多有 {settings.export_per_user_queue_limit} 个素材导出等待执行")


async def project_export_inputs(db: AsyncSession, user_id: str, project_id: str):
    project = await owned_project(db, user_id, project_id)
    tasks = list(
        await db.scalars(
            select(ProjectTaskModel)
            .where(ProjectTaskModel.project_id == project_id, ProjectTaskModel.deleted_at.is_(None))
            .order_by(ProjectTaskModel.sort_order, ProjectTaskModel.created_at, ProjectTaskModel.id)
        )
    )
    if not tasks:
        raise HTTPException(409, "主项目暂无子项目")
    progress = await video_progress_by_task(db, [task.id for task in tasks])
    missing = []
    for task in tasks:
        counts = progress.get(task.id)
        if not counts:
            missing.append(f"子项目「{task.title}」暂无视频任务，请完成后再进行导出")
        elif counts["completed"] < counts["total"]:
            count = counts["total"] - counts["completed"]
            missing.append(f"子项目「{task.title}」还有{count}个子任务没有完成，请完成后再进行导出")
    if missing:
        raise HTTPException(409, "\n".join(missing))
    return project, tasks


@router.get("/projects/{project_id}/material-exports/plan")
async def plan_project_material_exports(project_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    _, tasks = await project_export_inputs(db, user.id, project_id)
    return {"taskIds": [task.id for task in tasks]}


def project_zip_members(archives: list[tuple[str, str]]) -> list[dict]:
    members = []
    used = set()
    for name, url in archives:
        candidate = name
        suffix = 2
        while candidate.casefold() in used:
            tail = f" ({suffix})"
            candidate = name[:-4].encode()[: 240 - len(tail)].decode("utf-8", "ignore") + tail + ".zip"
            suffix += 1
        used.add(candidate.casefold())
        members.append({"arcname": candidate, "url": url})
    return members


@router.post("/projects/{project_id}/material-exports/bundle", status_code=202)
async def create_project_material_bundle(project_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    await db.scalar(select(UserModel).where(UserModel.id == user.id).with_for_update())
    project, tasks = await project_export_inputs(db, user.id, project_id)
    exports = MaterialExportModel
    rows = await db.scalars(
        select(exports)
        .where(
            exports.user_id == user.id,
            exports.deleted_at.is_(None),
            exports.export_kind == "materials",
            exports.status == "ready",
            exports.project_task_id.in_([task.id for task in tasks]),
        )
        .order_by(exports.created_at, exports.id)
    )
    latest = {row.project_task_id: row for row in rows}
    ids, inputs = [], []
    for task in tasks:
        row = latest.get(task.id)
        if not row or row.status != "ready" or not row.archive_url:
            raise HTTPException(409, f"子项目「{task.title}」的素材包尚未就绪，请先导出全部")
        if not is_user_owned_tos_url(row.archive_url, user.id):
            raise HTTPException(422, f"无法识别子项目「{task.title}」的素材包存储地址")
        original = (row.result_metadata or {}).get("downloadFilename")
        inputs.append((zip_filename([], {}, original[:-4]) if original and original.endswith(".zip") else await material_filename(db, task, user.id), row.archive_url))
        ids.append(row.id)

    filename = zip_filename([], {}, project.name)
    prior = await db.scalars(
        select(exports)
        .join(GenerationJobModel, GenerationJobModel.id == exports.generation_job_id)
        .where(exports.user_id == user.id, exports.deleted_at.is_(None), exports.export_kind == "project_materials", GenerationJobModel.project_id == project_id)
        .order_by(exports.created_at.desc(), exports.id)
    )
    for row in prior:
        if row.input_snapshot.get("exportIds") == ids and row.result_metadata.get("downloadFilename") == filename and row.status in {"queued", "running", "ready"}:
            return material_export_public(row)
        if row.status in {"queued", "running", "cancelling"}:
            raise HTTPException(409, "该主项目正在打包，请稍后重试")
        if row.status != "ready":
            row.deleted_at = utcnow()

    await check_material_export_queue(db, user.id)
    members = project_zip_members(inputs)
    for member, task in zip(members, tasks, strict=True):
        child = latest[task.id]
        identity = (child.result_metadata or {}).get("archiveIdentity")
        if identity:
            member["archiveIdentity"] = identity
        size = child.archive_size
        if size and size > 0:
            member["bytes"] = size
    entry = exports(
        id=uid("export"),
        user_id=user.id,
        project_task_id=tasks[0].id,
        export_kind="project_materials",
        input_snapshot={"exportIds": ids, "taskIds": sorted(latest), "members": members},
        result_metadata={"downloadFilename": filename, "projectBatchId": uid("batch")},
    )
    db.add(entry)
    await db.flush()
    export_id = entry.id
    job = await jobs.enqueue(db, "export", {"export_id": export_id, "project_bundle": True}, user_id=user.id, project_id=project_id, project_task_id=tasks[0].id)
    entry.generation_job_id = job.id
    await db.commit()
    await jobs.dispatch(job, lambda item: run_project_material_bundle(export_id, item))
    await db.refresh(entry)
    return material_export_public(entry)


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


@router.post("/tasks/{task_id}/material-exports", status_code=202)
async def create_material_export(task_id: str, user: CurrentUser, db: AsyncSession = Db, project_batch: bool = False) -> dict:
    # 用户级锁同时保护跨任务导出配额和同任务去重。
    await db.scalar(select(UserModel).where(UserModel.id == user.id).with_for_update())
    task = await owned_task(db, user.id, task_id)
    if project_batch:
        await project_export_inputs(db, user.id, task.project_id)
    return (await enqueue_material_exports(db, user.id, [task]))[0]


@router.get("/projects/{project_id}/material-exports")
async def get_project_material_exports(
    project_id: str, user: CurrentUser, db: AsyncSession = Db, include_active_bundle: bool = False, include_cancelled_bundle: bool = False
) -> list[dict]:
    await owned_project(db, user.id, project_id)
    exports = MaterialExportModel
    tasks = ProjectTaskModel
    rows = await db.scalars(
        select(exports)
        .join(tasks, tasks.id == exports.project_task_id)
        .where(
            tasks.project_id == project_id,
            tasks.deleted_at.is_(None),
            exports.user_id == user.id,
            exports.export_kind == "materials",
            exports.deleted_at.is_(None),
        )
        .order_by(tasks.sort_order, tasks.created_at, tasks.id, exports.created_at.desc(), exports.id.desc())
    )
    latest = {}
    for row in rows:
        latest.setdefault(row.project_task_id, row)
    output = [material_export_public(row) for row in latest.values()]
    if include_active_bundle or include_cancelled_bundle:
        bundle = await db.scalar(
            select(exports)
            .join(GenerationJobModel, GenerationJobModel.id == exports.generation_job_id)
            .where(
                exports.user_id == user.id,
                GenerationJobModel.project_id == project_id,
                exports.deleted_at.is_(None),
                exports.export_kind == "project_materials",
            )
            .order_by(exports.created_at.desc(), exports.id.desc())
            .limit(1)
        )
        if bundle and ((include_active_bundle and bundle.status in {"queued", "running", "cancelling"}) or (include_cancelled_bundle and bundle.status == "cancelled")):
            output.append(material_export_public(bundle))
    return output


@router.post("/projects/{project_id}/material-exports/{batch_id}/cancel")
async def cancel_project_material_exports(project_id: str, batch_id: str, user: CurrentUser, db: AsyncSession = Db) -> list[dict]:
    await db.scalar(select(UserModel).where(UserModel.id == user.id).with_for_update())
    await owned_project(db, user.id, project_id)
    exports = MaterialExportModel
    jobs_model = GenerationJobModel
    rows = (
        await db.execute(
            select(jobs_model, exports)
            .join(exports, exports.generation_job_id == jobs_model.id)
            .where(
                jobs_model.user_id == user.id,
                jobs_model.project_id == project_id,
                jobs_model.kind == "export",
                jobs_model.deleted_at.is_(None),
                exports.user_id == user.id,
                exports.deleted_at.is_(None),
                exports.export_kind.in_(("materials", "project_materials")),
                exports.result_metadata["projectBatchId"].as_string() == batch_id,
            )
            .order_by(jobs_model.id)
            .with_for_update(of=jobs_model)
        )
    ).all()
    if not rows:
        raise HTTPException(404, "导出批次不存在")
    now = utcnow()
    for job, item in rows:
        if item.status not in {"queued", "running", "cancelling"} or job.status not in {"queued", "running"}:
            continue
        if job.status == "queued":
            item.status, item.stage, item.finished_at = "cancelled", "已取消", now
            job.status, job.phase, job.finished_at = "cancelled", "cancelled", now
        elif job.phase != "cancelling":
            item.status, item.stage = "cancelling", "停止素材传输"
            item.result_metadata = {**item.result_metadata, "cancelRequestedAt": now.isoformat()}
            job.phase = "cancelling"
            if db.get_bind().dialect.name == "postgresql":
                await db.execute(select(func.pg_notify("material_export_cancel", job.id)))
    await db.commit()
    return [material_export_public(item) for _, item in rows]


@router.post("/projects/{project_id}/material-exports", status_code=202)
async def create_project_material_exports(project_id: str, user: CurrentUser, db: AsyncSession = Db) -> list[dict]:
    await db.scalar(select(UserModel).where(UserModel.id == user.id).with_for_update())
    _, tasks = await project_export_inputs(db, user.id, project_id)
    return await enqueue_material_exports(db, user.id, tasks, project_batch_id=uid("batch"))


async def enqueue_material_exports(db: AsyncSession, user_id: str, tasks: list[ProjectTaskModel], project_batch_id: str | None = None) -> list[dict]:
    active = {
        item.project_task_id: item
        for item in await db.scalars(
            select(MaterialExportModel).where(
                MaterialExportModel.user_id == user_id,
                MaterialExportModel.project_task_id.in_([task.id for task in tasks]),
                MaterialExportModel.export_kind == "materials",
                MaterialExportModel.status.in_(("queued", "running", "cancelling")),
                MaterialExportModel.deleted_at.is_(None),
            )
        )
    }
    existing_batch = next((item.result_metadata.get("projectBatchId") for item in active.values() if item.result_metadata.get("projectBatchId")), None)
    if project_batch_id and existing_batch:
        original = await db.scalars(
            select(MaterialExportModel).where(
                MaterialExportModel.user_id == user_id,
                MaterialExportModel.project_task_id.in_([task.id for task in tasks]),
                MaterialExportModel.deleted_at.is_(None),
                MaterialExportModel.result_metadata["projectBatchId"].as_string() == existing_batch,
            )
        )
        by_task = {**active, **{item.project_task_id: item for item in original}}
        return [material_export_public(by_task[task.id]) for task in tasks if task.id in by_task]
    pending = [task for task in tasks if task.id not in active]
    created = []
    if pending:
        await check_material_export_queue(db, user_id, len(pending))
        enqueued_at = utcnow()
        for task in pending:
            export, job = await enqueue_material_export(db, user_id, task, enqueued_at, project_batch_id)
            active[task.id] = export
            created.append(job)
        await db.commit()
    response = [material_export_public(active[task.id]) for task in tasks]
    for job in created:
        await jobs.dispatch(job, lambda item: _run_material_export(item.request["export_id"], item))
    return response


async def enqueue_material_export(db: AsyncSession, user_id: str, task: ProjectTaskModel, now: datetime, project_batch_id: str | None) -> tuple[MaterialExportModel, Job]:
    # 上一次成功的 ZIP 在替换成功前保持可下载。
    await db.execute(
        update(MaterialExportModel)
        .where(
            MaterialExportModel.project_task_id == task.id,
            MaterialExportModel.user_id == user_id,
            MaterialExportModel.export_kind == "materials",
            MaterialExportModel.deleted_at.is_(None),
            MaterialExportModel.status.in_(("failed", "cancelled")),
        )
        .values(deleted_at=now)
    )
    metadata = {"downloadFilename": await material_filename(db, task, user_id)}
    if project_batch_id:
        metadata["projectBatchId"] = project_batch_id
    export = MaterialExportModel(id=uid("export"), user_id=user_id, project_task_id=task.id, result_metadata=metadata)
    db.add(export)
    await db.flush()
    export_id = export.id
    job = await jobs.enqueue(
        db,
        "export",
        {"export_id": export_id},
        user_id=user_id,
        project_id=task.project_id,
        project_task_id=task.id,
        enqueued_at=now,
    )
    export.generation_job_id = job.id
    return export, job


@router.get("/tasks/{task_id}/material-exports")
async def list_material_exports(task_id: str, user: CurrentUser, db: AsyncSession = Db) -> list[dict]:
    await owned_task(db, user.id, task_id)
    items = list(
        (
            await db.execute(
                select(MaterialExportModel)
                .where(
                    MaterialExportModel.user_id == user.id,
                    MaterialExportModel.project_task_id == task_id,
                    MaterialExportModel.deleted_at.is_(None),
                    MaterialExportModel.export_kind != "project_materials",
                )
                .order_by(MaterialExportModel.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return [material_export_public(item) for item in items]


@router.get("/material-exports/{export_id}")
async def get_material_export(export_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    item = await db.get(MaterialExportModel, export_id)
    if not item or item.deleted_at is not None or item.user_id != user.id:
        raise HTTPException(404, "导出任务不存在")
    return material_export_public(item)


@router.get("/material-exports/{export_id}/download")
async def material_download(export_id: str, user: CurrentUser, db: AsyncSession = Db) -> dict:
    export = await db.get(MaterialExportModel, export_id)
    if not export or export.user_id != user.id or export.deleted_at is not None or export.export_kind not in {"materials", "project_materials"}:
        raise HTTPException(404, "素材导出不存在")
    if export.status != "ready" or not export.archive_url:
        raise HTTPException(409, "素材包尚未就绪")
    if not is_user_owned_tos_url(export.archive_url, user.id):
        raise HTTPException(422, "无法识别素材包存储地址")
    if export.export_kind == "project_materials":
        job = await db.get(GenerationJobModel, export.generation_job_id)
        if not job or not job.project_id:
            raise HTTPException(404, "主项目素材包不存在")
        _, tasks = await project_export_inputs(db, user.id, job.project_id)
        if export.input_snapshot.get("taskIds") != sorted(task.id for task in tasks):
            raise HTTPException(409, "主项目的子项目已变化，请重新点击下载全部")
    filename = (export.result_metadata or {}).get("downloadFilename")
    if not filename:
        task = await owned_task(db, user.id, export.project_task_id)
        filename = await material_filename(db, task, user.id)
    disposition = "attachment; filename=materials.zip; filename*=UTF-8''" + quote(filename, safe="")
    return {"url": await sign_attachment_url(export.archive_url, disposition)}


@router.get("/material-exports/{export_id}/events")
async def material_export_events(export_id: str, request: Request, user: CurrentUser, db: AsyncSession = Db) -> StreamingResponse:
    item = await db.get(MaterialExportModel, export_id)
    if not item or item.deleted_at is not None or item.user_id != user.id:
        raise HTTPException(404, "导出任务不存在")

    await db.close()

    async def stream():
        changed = export_notifications.subscribe(export_id)
        last = None
        refresh = True
        try:
            while not await request.is_disconnected() and await stream_session_active(request, user.id):
                listening = await export_notifications.ensure_connected()
                if refresh or changed.is_set() or not listening:
                    changed.clear()
                    async with session_factory() as session:
                        current = await session.get(MaterialExportModel, export_id)
                    if not current or current.deleted_at is not None or current.user_id != user.id:
                        return
                    marker = (current.status, current.progress, current.stage, current.updated_at)
                    if marker != last:
                        payload = {"type": "export", "export": material_export_public(current)}
                        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                        last = marker
                    if current.status in {"ready", "failed", "cancelled"}:
                        return
                refresh = not listening
                try:
                    await asyncio.wait_for(changed.wait(), timeout=15 if listening else 2)
                except TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            export_notifications.unsubscribe(export_id, changed)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
