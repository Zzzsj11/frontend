from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.admin_routes import public_models
from app.generation_preferences import public_channels
from app.public_model_catalog import public_capabilities


def test_channel_response_does_not_expose_internal_validation_or_debug_fields():
    item = {"channel": "official", "name": "Official", "available": True, "priority": 1, "unavailable_reason": None}
    private = {"credentials": {"secret": "synthetic"}, "capabilities": {"max_images": 6}}
    upstream = {"channels": [{**item, **private}], "selection_parameter": "channel", "accountConfig": "synthetic"}
    assert public_channels(upstream) == {"selection_parameter": "channel", "channels": [item]}
    assert upstream["channels"][0]["capabilities"] == {"max_images": 6}


@pytest.mark.asyncio
async def test_platform_model_listing_ordinary_user_receives_only_selection_fields(monkeypatch):
    capabilities = {
        "durations": {"min": 1, "max": 4, "debug": "private"},
        "billing": {"currency": "points", "supplierNotes": "private"},
        "resolutions": ["720p"],
        "resolutionLabels": {"720p": "HD", "notes": "private"},
        "debug": "private",
    }
    model = {"id": "sample", "kind": "video", "capabilities": capabilities, "supplierKey": "synthetic"}
    monkeypatch.setattr(public_models, "list_video_models", AsyncMock(return_value=[model]))
    result = await public_models.aigc_provider_models(SimpleNamespace(id="owner", role="user"))
    assert set(result) == {"provider", "count", "models"}
    assert result["models"] == [
        {
            "id": "sample",
            "kind": "video",
            "capabilities": {"durations": {"min": 1, "max": 4}, "billing": {"currency": "points"}, "resolutions": ["720p"], "resolutionLabels": {"720p": "HD"}},
        }
    ]
    assert public_capabilities({"resolutions": [{"secret": "private"}, "720p"]}) == {"resolutions": ["720p"]}


@pytest.mark.parametrize("provider_state", ["disabled", "deleted"])
def test_inactive_provider_hides_model_and_rejects_new_preference(client, monkeypatch, provider_state):
    import asyncio

    from sqlalchemy import select

    from app.database import session_factory
    from app.models import AiModelModel, AiProviderModel, utcnow

    code = "nano-banana-2.1-all-in-one"

    async def change(restore=None):
        async with session_factory() as db:
            provider = await db.scalar(select(AiProviderModel).join(AiModelModel).where(AiModelModel.code == code))
            previous = provider.status, provider.deleted_at
            if restore is not None:
                provider.status, provider.deleted_at = restore
            elif provider_state == "deleted":
                provider.deleted_at = utcnow()
            else:
                provider.status = "disabled"
            await db.commit()
            return previous

    deny_upstream = AsyncMock(side_effect=AssertionError("Invisible model must not reach the platform"))
    monkeypatch.setattr("app.generation_preferences.fetch_channels", deny_upstream)
    before = asyncio.run(change())
    try:
        assert code not in {item["id"] for item in client.get("/api/model-options?modality=image").json()}
        assert client.put("/api/generation-preferences/image", json={"model": code, "channel": None}).status_code == 422
        assert client.get(f"/api/model-options/{code}/channels").status_code == 422
        deny_upstream.assert_not_awaited()
    finally:
        asyncio.run(change(before))


def test_legacy_image_only_hidden_under_all_in_one_routing(client, monkeypatch):
    import asyncio
    from dataclasses import replace

    from sqlalchemy import select
    from test_multi_user import create_and_login_user

    from app import model_access
    from app.database import session_factory
    from app.models import AiModelModel, AiProviderModel

    image, chat = "legacy-fixture-image", "legacy-fixture-chat"
    _, headers = create_and_login_user(client, "legacy-catalog")

    async def seed():
        async with session_factory() as db:
            provider = await db.scalar(select(AiProviderModel.id).where(AiProviderModel.code == "all-in-one"))
            for code, modality in [(image, "image"), (chat, "chat")]:
                db.add(AiModelModel(id=code, code=code, name=code, modality=modality, provider_id=provider, provider_model_id=code))
            await db.commit()

    asyncio.run(seed())
    for route, visible in [("all-in-one", False), ("", True)]:
        monkeypatch.setattr(model_access, "settings", replace(model_access.settings, llm_channel=route))
        ids = {item["id"] for item in client.get("/api/model-options", headers=headers).json()}
        assert (image in ids) is visible and chat in ids
        assert "nano-banana-2.1-all-in-one" in ids
        response = client.put("/api/generation-preferences/image", headers=headers, json={"model": image, "channel": None})
        assert response.status_code == (200 if visible else 422)


@pytest.mark.asyncio
async def test_validation_cache_is_scoped_to_environment_account_and_model(monkeypatch):
    from dataclasses import replace

    from app import generation_preferences as prefs
    from app.schemas import ImageGenerationCreate

    fetch = AsyncMock(return_value={"channels": [{"channel": "route", "available": True}]})
    monkeypatch.setattr(prefs, "fetch_channels", fetch)
    cache = {}
    payload = ImageGenerationCreate(prompt="sample", channel="route")
    for env, account, model in [("test", "a", "m"), ("test", "a", "m"), ("test", "b", "m"), ("prod", "b", "m"), ("prod", "b", "n")]:
        monkeypatch.setattr(prefs, "settings", replace(prefs.settings, all_in_one_base_url="https://" + env + ".invalid"))
        await prefs.validate_selected_channel(SimpleNamespace(provider_model_id=model), account, "image", payload, cache)
    assert fetch.await_count == 4
