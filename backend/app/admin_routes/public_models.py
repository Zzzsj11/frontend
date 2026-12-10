from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.config import settings
from app.database import database_session
from app.media_providers.errors import ProviderError
from app.media_providers.generation import list_video_models
from app.model_access import visible_models_query
from app.models import AiModelModel
from app.public_model_catalog import public_capabilities, public_platform_model
from app.rbac import is_super_admin

router = APIRouter(prefix="/api")


@router.get("/model-options")
async def model_options(user: CurrentUser, modality: str | None = None, db: AsyncSession = Depends(database_session)):
    query = visible_models_query(AiModelModel.code, AiModelModel.name, AiModelModel.modality, AiModelModel.capabilities, AiModelModel.is_default)
    if modality:
        query = query.where(AiModelModel.modality == modality)
    rows = (await db.execute(query.order_by(AiModelModel.modality, AiModelModel.sort_order))).all()
    return [{"id": x.code, "name": x.name, "modality": x.modality, "capabilities": public_capabilities(x.capabilities), "isDefault": x.is_default} for x in rows]


@router.get("/aigc/models")
async def aigc_provider_models(user: CurrentUser):
    """实时查询 all in one 当前生成 Key 可见的视频模型；不做缓存。"""
    try:
        models = await list_video_models(user_id=user.id)
    except ProviderError as exc:
        raise HTTPException(502, f"上游模型列表查询失败：{exc}") from exc
    result = {"provider": "all-in-one", "count": len(models), "models": [public_platform_model(item) for item in models]}
    if is_super_admin(user):
        result.update(baseUrl=settings.all_in_one_base_url, apiKeySuffix=settings.all_in_one_api_key[-6:])
    return result
