from __future__ import annotations

import asyncio
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.auth import CurrentUser
from app.config import settings
from app.database import database_session
from app.models import DigitalHumanModel, DigitalHumanStyleModel, GenerationJobModel, ProjectCastModel, StoryboardLineCastModel, UserModel, utcnow
from app.project_access import uid, visible_humans_query
from app.schemas import DigitalHumanCreate, DigitalHumanUpdate, StyleCreate
from app.storage import is_user_owned_tos_url
from app.system_human_media import try_portrait_file_size

router = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)


@router.get("/digital-human-styles")
async def list_styles(user: CurrentUser, db: AsyncSession = Depends(database_session)) -> list[dict]:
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
async def create_style(payload: StyleCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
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
async def rename_style(style_id: str, payload: StyleCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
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
async def delete_style(style_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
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


def human_json(item: DigitalHumanModel, style_name: str | None = None, *, summary: bool = False) -> dict:
    identity = {
        "id": item.id,
        "name": item.name,
        "styleId": item.style_id,
        "style": style_name or "未分类",
        "avatar": item.avatar_thumbnail_url or item.avatar_url,
        "originalAvatar": item.avatar_url,
        "description": item.description,
        "assetCode": item.asset_code,
        "gender": item.gender,
        "scope": item.scope,
        "readOnly": item.scope == "system",
    }
    if summary:
        return identity
    return {
        **identity,
        "assetAvatarUrl": item.asset_avatar_url,
        "providerAssetAvatarUrls": {"yinghe": item.asset_avatar_url},
        "avatarPrompt": item.avatar_prompt,
        "ageDescription": item.age_description,
        "appearanceStyle": item.appearance_style,
        "clothingDescription": item.clothing_description,
        "suitableMusicStyles": item.suitable_music_styles,
        "systemPrompt": item.system_prompt,
    }


def visible_style(user_id: str):
    style = DigitalHumanStyleModel
    return and_(style.deleted_at.is_(None), or_(style.scope == "system", style.user_id == user_id))


@router.get("/digital-humans")
async def list_humans(user: CurrentUser, db: AsyncSession = Depends(database_session), summary: bool = False) -> list[dict]:
    human, style = DigitalHumanModel, DigitalHumanStyleModel
    query = visible_humans_query(user.id).add_columns(style.name).outerjoin(style, and_(style.id == human.style_id, visible_style(user.id)))
    if summary:
        query = query.options(
            load_only(human.id, human.name, human.style_id, human.avatar_url, human.avatar_thumbnail_url, human.description, human.asset_code, human.gender, human.scope)
        )
    return [human_json(item, name, summary=summary) for item, name in await db.execute(query)]


async def _sync_human_asset_avatar(human: DigitalHumanModel) -> None:
    """将人物原图注册到英合虚拟人物素材库，生成视频时用 asset:// 链接替代原始 TOS 路径以通过真人人脸校验。"""
    if settings.llm_channel == "all-in-one":
        return
    from app.media_providers.portraits import create_real_face_asset

    from ..error_logging import log_background_error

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


@router.post("/digital-humans", status_code=201)
async def create_human(payload: DigitalHumanCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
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
    size = await try_portrait_file_size(payload.avatar_url, user.id)
    item = DigitalHumanModel(id=human_id, user_id=user.id, scope="private", avatar_file_size=size, **payload.model_dump(exclude={"source_job_id"}))
    db.add(item)
    await db.commit()
    await _sync_human_asset_avatar(item)
    await db.commit()
    return human_json(item, style.name if style else None)


@router.patch("/digital-humans/{human_id}")
async def update_human(human_id: str, payload: DigitalHumanUpdate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    result = await db.execute(
        select(DigitalHumanModel).where(
            DigitalHumanModel.id == human_id, DigitalHumanModel.user_id == user.id, DigitalHumanModel.scope == "private", DigitalHumanModel.deleted_at.is_(None)
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404, "私有角色不存在")
    changes = payload.model_dump(exclude_unset=True)
    style_id = changes.get("style_id", item.style_id)
    style_name = None
    if style_id:
        style_name = await db.scalar(select(DigitalHumanStyleModel.name).where(DigitalHumanStyleModel.id == style_id, visible_style(user.id)))
        if style_name is None and "style_id" in changes:
            raise HTTPException(422, "角色分类不可用")
    for key, value in changes.items():
        if key in {"avatar_url", "avatar_thumbnail_url"} and value and not is_user_owned_tos_url(str(value), user.id):
            raise HTTPException(422, "角色图片必须存储在当前用户的素材目录")
        setattr(item, key, value)
    # 换图后旧资产链接失效，必须重新注册。
    if "avatar_url" in changes:
        item.asset_avatar_url = None
        item.avatar_file_size = await try_portrait_file_size(item.avatar_url, user.id)
        await db.commit()
        await _sync_human_asset_avatar(item)
    await db.commit()
    return human_json(item, style_name)


@router.delete("/digital-humans/{human_id}")
async def delete_human(human_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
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
