from __future__ import annotations

import asyncio
import dataclasses

import httpx
import pytest

from app.media_providers import errors as media_errors
from app.media_providers import portraits as media_portraits
from app.media_providers import protocols as media_protocols


def _fake_asset_client(detail_responses: list[str]) -> type:
    """构造虚拟资产接口的假客户端：create 固定返回 asset-test-1，detail 按序返回状态。"""
    import httpx

    class FakeAssetClient:
        def __init__(self, *args, **kwargs):
            self._detail_states = list(detail_responses)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url: str, headers=None, json=None) -> httpx.Response:
            request = httpx.Request("POST", url)
            if url.endswith("/v3/assets"):
                return httpx.Response(200, json={"code": 200, "data": {"id": "asset-test-1", "status": "Processing"}}, request=request)
            status = self._detail_states.pop(0) if self._detail_states else "Active"
            payload = {"code": 200, "data": {"id": "asset-test-1", "status": status}}
            if status in {"Rejected", "Failed"}:
                payload["data"]["errorMessage"] = "face check rejected"
            return httpx.Response(200, json=payload, request=request)

    return FakeAssetClient


def test_create_real_face_asset_polls_to_active(client, monkeypatch) -> None:

    async def fake_video_config():
        return ("https://api-aigc.test", {"Authorization": "Bearer test", "Content-Type": "application/json"})

    monkeypatch.setattr(media_protocols, "_video_config", lambda: ("https://api-aigc.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", _fake_asset_client(["Processing", "Active"]))

    asset_url = asyncio.run(media_portraits.create_real_face_asset("https://tos.test/face.jpg", name="mv-001"))
    assert asset_url == "asset://asset-test-1"


def test_create_real_face_asset_rejected_raises_friendly_error(client, monkeypatch) -> None:

    monkeypatch.setattr(media_protocols, "_video_config", lambda: ("https://api-aigc.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", _fake_asset_client(["Rejected"]))

    with pytest.raises(media_errors.ProviderError, match="虚拟资产审核未通过"):
        asyncio.run(media_portraits.create_real_face_asset("https://tos.test/face.jpg", name="mv-001"))


def test_create_real_face_asset_uses_v3_without_moderation(client, monkeypatch) -> None:
    """V3 素材接口：请求走 /v3/assets，且不再携带 Moderation 参数（V3 仅支持虚拟人像素材）。"""
    import httpx

    calls: list[dict] = []

    class FakeV3Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url: str, headers=None, json=None) -> httpx.Response:
            request = httpx.Request("POST", url)
            if url.endswith("/v3/assets"):
                calls.append(dict(json))
                return httpx.Response(200, json={"code": 200, "data": {"id": "asset-cn-1", "status": "Processing"}}, request=request)
            return httpx.Response(200, json={"code": 200, "data": {"id": "asset-cn-1", "status": "Active"}}, request=request)

    monkeypatch.setattr(media_protocols, "_video_config", lambda: ("https://api-aigc.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeV3Client)

    asset_url = asyncio.run(media_portraits.create_real_face_asset("https://tos.test/face.jpg", name="mv-001"))
    assert asset_url == "asset://asset-cn-1"
    assert len(calls) == 1
    assert "Moderation" not in calls[0]


async def test_resolve_asset_avatar_urls_maps_human_tos_to_asset(client) -> None:
    from app.api.videos import _resolve_asset_avatar_urls
    from app.database import session_factory
    from app.models import DigitalHumanModel

    async with session_factory() as db:
        db.add(
            DigitalHumanModel(
                id="dh-asset-map",
                user_id="admin",
                name="asset-map",
                description="",
                avatar_url="https://tos.test/human.jpg",
                avatar_thumbnail_url="https://tos.test/human-thumb.jpg",
                asset_avatar_url="asset://human-1",
                scope="private",
            )
        )
        await db.commit()

    async with session_factory() as db:
        result = await _resolve_asset_avatar_urls(
            db,
            ["https://tos.test/human.jpg", "https://tos.test/scene.png", "https://tos.test/human-thumb.jpg", "asset://already-asset"],
        )
    # 头像（原图与缩略图）映射为 asset://，非头像 URL（场景图、已是 asset:// 的）原样保留
    assert result == ["asset://human-1", "https://tos.test/scene.png", "asset://human-1", "asset://already-asset"]


def test_video_generation_endpoint_uses_asset_avatar_url(client, monkeypatch, isolated_jobs_db) -> None:
    """端到端：POST /api/generations/videos 时，数字人头像 TOS 路径在进入生成器前保留公开 TOS URL。"""
    import time

    from app.api import videos as videos_api

    user = client.get("/api/auth/me").json()
    captured: dict[str, object] = {}

    async def fake_video(payload, job) -> dict:
        captured["image_urls"] = list(payload.image_urls)
        captured["prompt"] = payload.prompt
        return {"videoUrl": "https://tos.test/videos/ok.mp4", "coverUrl": "https://tos.test/images/ok.png", "duration": 5}

    monkeypatch.setattr(videos_api, "generate_video", fake_video)

    async def _seed_human() -> None:
        from app.database import session_factory
        from app.models import DigitalHumanModel

        async with session_factory() as db:
            db.add(
                DigitalHumanModel(
                    id="dh-video-asset",
                    user_id=user["id"],
                    name="video-asset",
                    description="",
                    avatar_url="https://tos.test/video-human.jpg",
                    asset_avatar_url="asset://video-human-1",
                    scope="private",
                )
            )
            await db.commit()

    asyncio.run(_seed_human())
    response = client.post(
        "/api/generations/videos",
        json={"prompt": "test video", "image_urls": ["https://tos.test/video-human.jpg", "https://tos.test/scene.png"]},
    )
    assert response.status_code == 202
    job_id = response.json()["id"]
    for _ in range(50):
        state = client.get(f"/api/generations/{job_id}").json()
        if state["status"] in {"succeeded", "failed"}:
            break
        time.sleep(0.05)
    assert state["status"] == "succeeded"
    assert captured["image_urls"] == ["https://tos.test/video-human.jpg", "https://tos.test/scene.png"]
    assert captured["prompt"] == "test video"

    captured.clear()
    response = client.post(
        "/api/generations/videos",
        json={
            "prompt": "test Wan reference video",
            "model": "wan3.0-video-prime-all-in-one",
            "image_urls": ["https://tos.test/video-human.jpg"],
            "resolution": "720p",
            "duration": 5,
        },
    )
    assert response.status_code == 202
    job_id = response.json()["id"]
    for _ in range(50):
        state = client.get(f"/api/generations/{job_id}").json()
        if state["status"] in {"succeeded", "failed"}:
            break
        time.sleep(0.05)
    assert state["status"] == "succeeded"
    assert captured["image_urls"] == ["https://tos.test/video-human.jpg"]


def test_h3_endpoint_enforces_official_reference_capabilities(client) -> None:
    base = {
        "prompt": "故宫舞蹈",
        "model": "minimax-h3-all-in-one",
        "image_urls": ["https://tos.test/person.jpg"],
    }
    too_many_videos = client.post(
        "/api/generations/videos",
        json={**base, "video_urls": [f"https://tos.test/dance-{index}.mp4" for index in range(4)]},
    )
    assert too_many_videos.status_code == 422

    audio_only = client.post(
        "/api/generations/videos",
        json={"prompt": "故宫舞蹈", "model": "minimax-h3-all-in-one", "audio_urls": ["https://tos.test/music.wav"]},
    )
    assert audio_only.status_code == 422
    assert "不能单独使用" in audio_only.json()["detail"]


@pytest.fixture
def owned_avatar_tos(monkeypatch):
    """Legacy asset adapter tests use an explicit test-only media origin."""
    from app import storage

    monkeypatch.setattr(storage, "settings", dataclasses.replace(storage.settings, tos_public_domain="avatars.tos.test"))


def test_create_human_registers_asset_avatar(client, monkeypatch, owned_avatar_tos) -> None:
    """用户上传人物时自动注册英合 asset://。"""
    from app.workspace import characters as workspace_characters

    user_id = client.get("/api/auth/me").json()["id"]
    created: list[str] = []

    async def fake_create_asset(public_url: str, *, name: str) -> str:
        created.append(public_url)
        return f"asset://user-{len(created)}"

    monkeypatch.setattr("app.media_providers.portraits.create_real_face_asset", fake_create_asset)
    payload = {
        "name": "上传人物-测试",
        "description": "t",
        "avatar_url": f"https://avatars.tos.test/users/{user_id}/face.jpg",
        "source": "uploaded",
    }
    response = client.post("/api/digital-humans", json=payload)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["assetAvatarUrl"] == "asset://user-1"
    assert body["providerAssetAvatarUrls"] == {"yinghe": "asset://user-1"}
    assert body["originalAvatar"] == payload["avatar_url"]  # TOS 原路径保留
    assert created == [payload["avatar_url"]]
    assert workspace_characters._sync_human_asset_avatar is not None  # 引用保证函数存在


def test_update_human_re_registers_asset_avatar_on_avatar_change(client, monkeypatch, owned_avatar_tos) -> None:
    """换图（重新生成形象）后旧资产失效，自动用新图重新注册 asset。"""
    from app.database import session_factory
    from app.models import DigitalHumanModel

    user_id = client.get("/api/auth/me").json()["id"]
    created: list[str] = []

    async def fake_create_asset(public_url: str, *, name: str) -> str:
        created.append(public_url)
        return f"asset://user-{len(created)}"

    async def fake_file_size(url, owner):
        assert owner == user_id
        return 1024 if url.endswith("/old.jpg") else 2048

    async def stored_size(human_id):
        async with session_factory() as db:
            return (await db.get(DigitalHumanModel, human_id)).avatar_file_size

    monkeypatch.setattr("app.media_providers.portraits.create_real_face_asset", fake_create_asset)
    monkeypatch.setattr("app.workspace.characters.try_portrait_file_size", fake_file_size)
    first = client.post(
        "/api/digital-humans",
        json={"name": "换图人物", "description": "t", "avatar_url": f"https://avatars.tos.test/users/{user_id}/old.jpg", "source": "uploaded"},
    ).json()
    assert first["assetAvatarUrl"] == "asset://user-1"
    assert asyncio.run(stored_size(first["id"])) == 1024

    second = client.patch(
        f"/api/digital-humans/{first['id']}",
        json={"avatar_url": f"https://avatars.tos.test/users/{user_id}/new.jpg"},
    )
    assert second.status_code == 200, second.text
    assert second.json()["assetAvatarUrl"] == "asset://user-2"
    assert asyncio.run(stored_size(first["id"])) == 2048
    assert created == [
        f"https://avatars.tos.test/users/{user_id}/old.jpg",
        f"https://avatars.tos.test/users/{user_id}/new.jpg",
    ]

    # 未换图时（只改名字）不重新注册资产
    renamed = client.patch(f"/api/digital-humans/{first['id']}", json={"name": "改名字"})
    assert renamed.json()["assetAvatarUrl"] == "asset://user-2"
    assert len(created) == 2


def test_create_human_asset_failure_degrades_gracefully(client, monkeypatch, owned_avatar_tos) -> None:
    """资产注册失败不阻断数字人创建：接口正常返回，assetAvatarUrl 为空，后续由启动任务兜底。"""
    user_id = client.get("/api/auth/me").json()["id"]
    from app.media_providers.errors import ProviderError

    async def boom(public_url: str, *, name: str) -> str:
        raise ProviderError("上游挂了")

    monkeypatch.setattr("app.media_providers.portraits.create_real_face_asset", boom)
    response = client.post(
        "/api/digital-humans",
        json={"name": "降级人物", "description": "t", "avatar_url": f"https://avatars.tos.test/users/{user_id}/face.jpg", "source": "uploaded"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["assetAvatarUrl"] is None
    assert response.json()["providerAssetAvatarUrls"] == {"yinghe": None}
    assert response.json()["originalAvatar"].startswith("https://")
