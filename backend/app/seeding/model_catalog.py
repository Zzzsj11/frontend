from __future__ import annotations

from app.config import settings
from app.models import AiModelModel, AiProviderModel
from app.seeding.legacy_models import legacy_model_defaults


async def seed_models(session) -> None:
    provider = await session.get(AiProviderModel, "provider-yinghe")
    if not provider:
        provider = AiProviderModel(id="provider-yinghe", code="yinghe", name="银河 API", base_url="", status="inactive" if settings.llm_channel == "all-in-one" else "active")
        session.add(provider)
    runninghub_provider = await session.get(AiProviderModel, "provider-runninghub")
    if not runninghub_provider:
        runninghub_provider = AiProviderModel(
            id="provider-runninghub", code="runninghub", name="RunningHub", base_url="", status="inactive" if settings.llm_channel == "all-in-one" else "active"
        )
        session.add(runninghub_provider)
    yseeai_provider = await session.get(AiProviderModel, "provider-yseeai")
    if not yseeai_provider:
        yseeai_provider = AiProviderModel(
            id="provider-yseeai",
            code="yseeai",
            name="英和海外",
            base_url="https://api-aigc.yseeai.com",
            status="inactive" if settings.llm_channel == "all-in-one" else "active",
        )
        session.add(yseeai_provider)
    toapis_provider = await session.get(AiProviderModel, "provider-toapis")
    if not toapis_provider:
        toapis_provider = AiProviderModel(
            id="provider-toapis",
            code="toapis",
            name="ToAPIs",
            base_url="https://toapis.cn",
            status="inactive" if settings.llm_channel == "all-in-one" else "active",
        )
        session.add(toapis_provider)
    all_in_one_provider = await session.get(AiProviderModel, "provider-all-in-one")
    if not all_in_one_provider:
        all_in_one_provider = AiProviderModel(id="provider-all-in-one", code="all-in-one", name="all in one", base_url=settings.all_in_one_base_url, status="active")
        session.add(all_in_one_provider)
    defaults = legacy_model_defaults()
    from app.all_in_one_catalog import rows as all_in_one_rows

    source_caps = {item[2]: item[6] for item in defaults}
    defaults.extend(
        (
            "model-" + row["code"],
            all_in_one_provider.id,
            row["code"],
            row["name"],
            row["modality"],
            row["provider_model_id"],
            row["capabilities"],
            row["code"] in {"gemini-3.8-flash-all-in-one", "nano-banana-2.1-all-in-one", "doubao-seedance-2.0-all-in-one"},
        )
        for row in all_in_one_rows(source_caps)
    )
    for mid, model_provider_id, code, name, modality, provider_id, capabilities, is_default in defaults:
        if (settings.llm_channel == "all-in-one" or modality == "video") and model_provider_id != all_in_one_provider.id:
            continue
        if code in {
            "doubao-seedance-2.0",
            "doubao-seedance-2.0-mini",
            "doubao-seedance-2.0-fast",
            "wan3.0-video",
            "wan3.0-video-prime",
            "kling-v3",
            "happyhorse-1.1-t2v",
            "happyhorse-1.1-i2v",
            "happyhorse-1.1-r2v",
            "veo-3.1-generate-preview",
            "veo-3.1-fast-generate-preview",
            "gemini-omni-flash-preview",
            "grok-video-1.5",
            "viduq3-turbo",
            "viduq3-pro",
            "viduq3",
            "minimax-h3-runninghub",
            "minimax-h3",
        }:
            capabilities = {**capabilities, "systemManaged": True}
        provider_configured = (
            bool(settings.yseeai_api_key) if model_provider_id == yseeai_provider.id else bool(settings.toapis_api_key) if model_provider_id == toapis_provider.id else True
        )
        model = await session.get(AiModelModel, mid)
        if not model:
            session.add(
                AiModelModel(
                    id=mid,
                    provider_id=model_provider_id,
                    code=code,
                    name=name,
                    modality=modality,
                    provider_model_id=provider_id or code,
                    capabilities=capabilities,
                    status="inactive"
                    if code in {"gemini-nano-banana-2.1", "gpt-6-sol-all-in-one"}
                    else "active"
                    if provider_configured or settings.app_env != "production"
                    else "inactive",
                    user_visible=code not in {"gemini-nano-banana-2.1", "gpt-6-sol-all-in-one"},
                    is_default=is_default,
                )
            )
        elif (capabilities or {}).get("systemManaged"):
            # 模型能力属于系统种子配置；启动时同步升级已有环境，避免仅新库生效。
            model.name = name
            model.provider_model_id = provider_id or code
            model.capabilities = capabilities
            # 系统维护协议与能力；管理员维护启停和可见性，重启不得撤销人工操作。
            if not provider_configured and settings.app_env == "production":
                model.status = "inactive"
