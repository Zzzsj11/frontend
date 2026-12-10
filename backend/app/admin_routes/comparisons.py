from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_routes.audit import audit
from app.agent_attribution import require_generation_attribution
from app.auth import CurrentUser
from app.config import settings
from app.database import database_session
from app.general_outline_comparison import compare_general_outlines
from app.generation_constraints import GENERAL_STORYBOARD_MAX_SHOTS
from app.llm_comparison import CHAT_TEST_MODELS, compare_chat_models
from app.rbac import require_super_admin
from app.token_usage import add_llm_call_log, add_token_usage

router = APIRouter(prefix="/api/admin", tags=["admin"])


class ChatComparisonIn(BaseModel):
    system_prompt: str = Field(default="", max_length=12000)
    prompt: str = Field(min_length=1, max_length=30000)
    models: list[str] = Field(min_length=1, max_length=6)
    channels: dict[str, Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")] | None] = Field(default_factory=dict, max_length=6)
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int = Field(default=2048, ge=1, le=8192)


class GeneralOutlineComparisonIn(BaseModel):
    models: list[str] = Field(min_length=1, max_length=6)
    channels: dict[str, Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")] | None] = Field(default_factory=dict, max_length=6)
    genre: str = Field(min_length=1, max_length=120)
    secondary_category: str = Field(default="", max_length=120)
    tertiary_category: str = Field(default="", max_length=120)
    season: str = Field(default="", max_length=80)
    gender: str = Field(default="", max_length=32)
    age_group: str = Field(default="", max_length=80)
    visual_style: str = Field(default="", max_length=1000)
    empty_shot_count: int = Field(ge=0, le=GENERAL_STORYBOARD_MAX_SHOTS)
    character_shot_count: int = Field(ge=0, le=GENERAL_STORYBOARD_MAX_SHOTS)
    total_duration: float = Field(gt=0, le=600)
    extra_requirement: str = Field(default="", max_length=4000)
    overall_prompt: str = Field(default="", max_length=8000)
    character_name: str = Field(default="测试人物", min_length=1, max_length=120)
    character_age: str = Field(default="", max_length=120)
    character_appearance: str = Field(default="", max_length=1000)
    character_clothing: str = Field(default="", max_length=1000)


@router.get("/chat-comparison/models")
async def chat_comparison_models(user: CurrentUser):
    require_super_admin(user)
    return [
        {"code": item.code, "name": item.name, "protocol": item.protocol} for item in CHAT_TEST_MODELS if settings.llm_channel != "all-in-one" or item.code.endswith("-all-in-one")
    ]


@router.get("/chat-comparison/models/{model}/channels")
async def comparison_model_channels(model: str, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    await db.close()
    from ..public_model_catalog import public_channels

    return public_channels(await _comparison_channels(model, user.id))


async def _comparison_channels(model: str, user_id: str):
    allowed = {item.code for item in CHAT_TEST_MODELS if item.code.endswith("-all-in-one")}
    if model not in allowed:
        raise HTTPException(422, "此模型不支持平台渠道选择")
    from ..generation_preferences import fetch_channels

    return await fetch_channels(model, user_id)


async def validate_comparison_channels(models: list[str], channels: dict[str, str | None], user_id: str) -> None:
    if set(channels) - set(models):
        raise HTTPException(422, "渠道配置包含未选择的模型")
    for model, channel in channels.items():
        if channel is None:
            continue
        catalog = await _comparison_channels(model, user_id)
        if not any(item.get("channel") == channel and item.get("available") is True for item in catalog["channels"]):
            raise HTTPException(422, "所选测试渠道不可用，请重新选择")


@router.post("/chat-comparison/run", dependencies=[Depends(require_generation_attribution)])
async def run_chat_comparison(payload: ChatComparisonIn, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    models = list(dict.fromkeys(payload.models))
    allowed = {item.code for item in CHAT_TEST_MODELS if settings.llm_channel != "all-in-one" or item.code.endswith("-all-in-one")}
    unknown = [model for model in models if model not in allowed]
    if unknown:
        raise HTTPException(422, f"不支持的 Chat 模型：{', '.join(unknown)}")
    # Detach the already-authorized user and return the connection before waiting for a provider.
    await db.close()
    await validate_comparison_channels(models, payload.channels, user.id)
    messages = ([{"role": "system", "content": payload.system_prompt}] if payload.system_prompt else []) + [{"role": "user", "content": payload.prompt}]
    results = await compare_chat_models(
        models=models,
        system_prompt=payload.system_prompt,
        prompt=payload.prompt,
        temperature=payload.temperature,
        max_tokens=payload.max_tokens,
        channels=payload.channels,
    )
    for result in results:
        usage = {
            **(result["usage"].get("raw") or {}),
            "requestedChannel": payload.channels.get(result["model"]),
            "routingMode": "specified" if payload.channels.get(result["model"]) else "automatic",
        }
        add_token_usage(
            db,
            operation="admin_chat_comparison",
            provider=result.get("provider") or result["protocol"],
            model=result["model"],
            usage=usage,
            user_id=user.id,
            request_id=result.get("requestId"),
        )
        add_llm_call_log(
            db,
            operation="admin_chat_comparison",
            provider=result.get("provider") or result["protocol"],
            model=result["model"],
            usage=usage,
            user_id=user.id,
            request_id=result.get("requestId"),
            status=result["status"],
            error=result["error"],
            duration_ms=result["durationMs"],
            request_messages=messages,
            response_text=result["text"],
        )
    await audit(
        db,
        request,
        user,
        "chat_comparison.run",
        "llm_comparison",
        after={"models": models, "channels": payload.channels, "temperature": payload.temperature, "maxTokens": payload.max_tokens},
    )
    await db.commit()
    return {"results": results}


@router.post("/chat-comparison/general-outline", dependencies=[Depends(require_generation_attribution)])
async def run_general_outline_comparison(payload: GeneralOutlineComparisonIn, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    if payload.empty_shot_count + payload.character_shot_count < 1:
        raise HTTPException(422, "镜头总数至少为 1")
    if payload.empty_shot_count + payload.character_shot_count > GENERAL_STORYBOARD_MAX_SHOTS:
        raise HTTPException(422, f"通用分镜最多生成 {GENERAL_STORYBOARD_MAX_SHOTS} 个镜头")
    models = list(dict.fromkeys(payload.models))
    allowed = {item.code for item in CHAT_TEST_MODELS if settings.llm_channel != "all-in-one" or item.code.endswith("-all-in-one")}
    unknown = [model for model in models if model not in allowed]
    if unknown:
        raise HTTPException(422, f"不支持的 Chat 模型：{', '.join(unknown)}")
    await db.close()
    await validate_comparison_channels(models, payload.channels, user.id)
    config = payload.model_dump(exclude={"channels", "models", "character_name", "character_age", "character_appearance", "character_clothing"})
    selected_humans = []
    if payload.character_shot_count:
        selected_humans = [
            {
                "id": "comparison-character-1",
                "name": payload.character_name,
                "ageDescription": payload.character_age,
                "appearanceStyle": payload.character_appearance,
                "clothingDescription": payload.character_clothing,
            }
        ]
    results = await compare_general_outlines(models=models, config=config, selected_humans=selected_humans, channels=payload.channels)
    for result in results:
        for call in result["calls"]:
            call["usage"] = {
                **(call.get("usage") or {}),
                "requestedChannel": payload.channels.get(result["model"]),
                "routingMode": "specified" if payload.channels.get(result["model"]) else "automatic",
            }
            add_token_usage(
                db,
                operation="admin_general_outline_comparison",
                provider=result.get("provider") or result["protocol"],
                model=result["model"],
                usage=call.get("usage"),
                user_id=user.id,
                request_id=call.get("requestId"),
            )
            add_llm_call_log(
                db,
                operation="admin_general_outline_comparison",
                provider=result.get("provider") or result["protocol"],
                model=result["model"],
                usage=call.get("usage"),
                user_id=user.id,
                request_id=call.get("requestId"),
                status=call["status"],
                error=call.get("error", ""),
                duration_ms=call["durationMs"],
                request_messages=call["requestMessages"],
                response_text=call["responseText"],
                prompt_key=call.get("promptKey", ""),
                prompt_version=call.get("promptVersion", 0),
            )
    await audit(
        db,
        request,
        user,
        "general_outline_comparison.run",
        "llm_comparison",
        after={"models": models, "channels": payload.channels, "emptyShotCount": payload.empty_shot_count, "characterShotCount": payload.character_shot_count},
    )
    await db.commit()
    public_results = [
        {key: value for key, value in result.items() if key != "calls"}
        | {"callMetrics": [{"operation": call["operation"], "status": call["status"], "durationMs": call["durationMs"]} for call in result["calls"]]}
        for result in results
    ]
    return {"results": public_results}
