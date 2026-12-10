from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.config import settings
from app.models import AiModelModel, AiProviderModel


def active_model_query(*columns):
    return (
        select(*columns)
        .select_from(AiModelModel)
        .join(AiProviderModel, AiProviderModel.id == AiModelModel.provider_id)
        .where(AiModelModel.status == "active", AiModelModel.deleted_at.is_(None), AiProviderModel.status == "active", AiProviderModel.deleted_at.is_(None))
    )


def visible_models_query(*columns):
    from .all_in_one_catalog import VIDEO_MODEL_CODES

    query = active_model_query(*columns).where(
        AiModelModel.user_visible.is_(True),
        or_(AiModelModel.modality != "video", AiModelModel.code.in_(VIDEO_MODEL_CODES)),
    )
    if settings.llm_channel == "all-in-one":
        query = query.where(or_(AiModelModel.modality != "image", AiModelModel.code.endswith("-all-in-one")))
    return query


async def active_models(db: AsyncSession, codes: set[str], modality: str, *, snapshot_only: bool = False) -> dict:
    query = active_model_query(AiModelModel, AiProviderModel).where(AiModelModel.code.in_(codes), AiModelModel.modality == modality)
    if snapshot_only:
        query = query.options(
            load_only(AiModelModel.code, AiModelModel.modality, AiModelModel.provider_model_id, AiModelModel.capabilities, AiModelModel.user_visible, raiseload=True),
            load_only(AiProviderModel.code, raiseload=True),
        )
    rows = (await db.execute(query)).all()
    return {model.code: (model, provider) for model, provider in rows}


async def require_active_model(db: AsyncSession, code: str, modality: str, *, models=None) -> tuple[AiModelModel, AiProviderModel]:
    if settings.llm_channel == "all-in-one" and not code.endswith("-all-in-one"):
        raise HTTPException(422, "旧渠道模型已停用，请选择平台模型")
    if modality == "video":
        from .all_in_one_catalog import VIDEO_MODEL_CODES

        if code not in VIDEO_MODEL_CODES:
            raise HTTPException(422, "该视频模型已退役，请选择当前视频模型")
    candidates = models if models is not None else await active_models(db, {code}, modality)
    row = candidates.get(code)
    if not row:
        label = {"chat": "文本", "image": "图片", "video": "视频", "audio": "音频"}.get(modality, "生成")
        raise HTTPException(422, f"不支持或已停用的{label}模型：{code}")
    if row[1].code == "toapis" and modality == "image" and not settings.toapis_api_key:
        raise HTTPException(422, "ToAPIs 图片渠道尚未配置 API Key，请联系管理员")
    if row[1].code == "all-in-one" and not settings.all_in_one_api_key:
        raise HTTPException(422, "all in one 渠道尚未配置 API Key，请联系管理员")
    return row
