from __future__ import annotations

import asyncio

import httpx
import pytest
from job_fixtures import _insert_job, _job_row

from app import jobs as job_service
from app import storage
from app.media_providers import errors as media_errors
from app.media_providers import generation as media_generation
from app.media_providers import kling as media_kling
from app.media_providers import polling as media_polling
from app.media_providers import protocols as media_protocols
from app.media_providers import seedance as media_seedance
from app.media_providers import wan as media_wan


async def test_generate_image_uses_stable_job_idempotency_key(client, monkeypatch) -> None:
    import httpx

    from app.schemas import ImageGenerationCreate

    class FakeImageClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url: str, headers=None, json=None) -> httpx.Response:
            assert url.endswith("/image/generation/tasks")
            assert headers["Idempotency-Key"] == "job-image-idem:image"
            return httpx.Response(200, json={"code": 200, "data": {"taskId": "image-task-1", "status": "queued"}}, request=httpx.Request("POST", url))

        async def get(self, url: str, headers=None) -> httpx.Response:
            assert headers["Idempotency-Key"] == "job-image-idem:image"
            return httpx.Response(
                200,
                json={"code": 200, "data": {"status": "SUCCESS", "resultUrls": ["https://upstream.test/image.png"]}},
                request=httpx.Request("GET", url),
            )

    async def fake_import_remote_image(url, prefix):
        return (f"https://tos.test/{prefix}/image.png", f"https://tos.test/{prefix}/thumb.png")

    monkeypatch.setattr(media_protocols, "_image_config", lambda: ("https://api-aigc.test", {"Authorization": "Bearer test", "Idempotency-Key": "random"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeImageClient)
    monkeypatch.setattr(storage, "import_remote_image", fake_import_remote_image)

    _insert_job("job-image-idem", kind="image")
    from app.jobs import jobs as job_manager

    job = await job_manager.get("job-image-idem")
    assert job is not None
    job.user_id = "u1"
    result = await media_generation.generate_image(ImageGenerationCreate(prompt="测试"), job)

    assert result["providerTaskId"] == "image-task-1"
    assert job.idempotency_key == "job-image-idem:image"
    assert _job_row("job-image-idem")["idempotency_key"] == "job-image-idem:image"


async def test_toapis_banana_image_contract_and_tos_result(client, monkeypatch) -> None:
    import httpx

    from app.jobs import jobs as job_manager
    from app.schemas import ImageGenerationCreate

    submitted = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, headers=None, json=None):
            submitted.update(url=url, headers=headers, payload=json)
            return httpx.Response(200, json={"id": "tsk_img_1", "status": "pending"}, request=httpx.Request("POST", url))

    async def fake_poll(*args, **kwargs):
        return {"status": "completed", "result": {"data": [{"url": "https://files.toapis.cn/result.png"}]}, "usage": {"total_tokens": 10}}

    async def fake_import(url, prefix):
        assert url == "https://files.toapis.cn/result.png"
        return ("https://tos.test/original.png", "https://tos.test/thumb.png")

    monkeypatch.setattr(media_protocols, "_toapis_config", lambda: ("https://toapis.cn", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(media_polling, "_poll_scheduled", fake_poll)
    monkeypatch.setattr(storage, "import_remote_image", fake_import)
    _insert_job("job-banana-image")
    job = await job_manager.get("job-banana-image")
    assert job is not None
    job.request = {"_provider": "toapis", "_providerModelId": "gemini-nano-banana-2.1", "model": "gemini-nano-banana-2.1"}
    job.user_id = "u1"
    result = await media_generation.generate_image(ImageGenerationCreate(prompt="portrait", size="1024x1536", resolution="2K", images=["https://tos.test/reference.png"]), job)
    assert submitted["url"] == "https://toapis.cn/v1/images/generations"
    assert submitted["payload"] == {
        "model": "gemini-nano-banana-2.1",
        "prompt": "portrait",
        "size": "2:3",
        "n": 1,
        "metadata": {"resolution": "2K"},
        "client_business_id": job.id,
        "image_urls": ["https://tos.test/reference.png"],
    }
    assert result["provider"] == "toapis"
    assert result["urls"] == ["https://tos.test/original.png"]
    assert _job_row(job.id)["provider_task_id"] == "tsk_img_1"


async def test_generate_video_v3_seedance_flow(client, monkeypatch) -> None:
    """V3 视频全链路：创建返回官方报文 id，轮询 succeeded 后从 content.video_url 落库，last_frame_url 做封面。"""
    import httpx

    from app.schemas import VideoGenerationCreate

    class FakeV3VideoClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url: str, headers=None, json=None) -> httpx.Response:
            assert url.endswith("/v3/video/tasks")
            assert headers["Idempotency-Key"] == "job-v3-video:reference"
            assert json.get("return_last_frame") is True
            return httpx.Response(200, json={"id": "cgt-test-1", "status": "queued", "model": "doubao-seedance-2.0"}, request=httpx.Request("POST", url))

        async def get(self, url: str, headers=None) -> httpx.Response:
            assert url.endswith("/v3/video/tasks/cgt-test-1")
            return httpx.Response(
                200,
                json={
                    "id": "cgt-test-1",
                    "status": "succeeded",
                    "content": {"video_url": "https://upstream.test/v.mp4", "last_frame_url": "https://upstream.test/last.png"},
                    "usage": {"completion_tokens": 60682, "total_tokens": 60682},
                },
                request=httpx.Request("GET", url),
            )

    async def fake_import_remote(url, prefix, name):
        return f"https://tos.test/{prefix}/{name}"

    async def fake_import_remote_image(url, prefix):
        return (f"https://tos.test/{prefix}/cover.png", f"https://tos.test/{prefix}/thumb.png")

    monkeypatch.setattr(media_protocols, "_video_config", lambda: ("https://api-aigc.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeV3VideoClient)
    monkeypatch.setattr(storage, "import_remote", fake_import_remote)
    monkeypatch.setattr(storage, "import_remote_image", fake_import_remote_image)

    _insert_job("job-v3-video", kind="video")
    from app.jobs import jobs as job_manager

    job = await job_manager.get("job-v3-video")
    assert job is not None
    job.user_id = "u1"
    job.request = {"model": "doubao-seedance-2.0", "duration": 5, "ratio": "16:9"}
    request = VideoGenerationCreate(prompt="测试提示词", image_urls=["asset://asset-1"], generate_audio=False, ratio="16:9", resolution="480p", duration=5, watermark=False)
    result = await media_generation.generate_video(request, job)

    assert result["providerTaskId"] == "cgt-test-1"
    assert result["videoUrl"] == "https://tos.test/users/u1/generated/videos/cgt-test-1.mp4"
    assert result["coverUrl"] == "https://tos.test/users/u1/generated/covers/cover.png"
    assert result["sourceUrl"] == "https://upstream.test/v.mp4"
    assert result["usage"]["total_tokens"] == 60682


async def test_model_capabilities_can_omit_unsupported_provider_fields(client, monkeypatch) -> None:
    import httpx

    from app.jobs import jobs as job_manager
    from app.schemas import VideoGenerationCreate

    captured = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    async def fake_post(_client, url, *, headers, payload, job, provider):
        captured.update(payload)
        return httpx.Response(200, json={"id": "cgt-kling-1"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(media_protocols, "_video_config", lambda: ("https://api-aigc.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(media_protocols, "_post_idempotent_video_create", fake_post)

    _insert_job("job-kling-submit", kind="video")
    job = await job_manager.get("job-kling-submit")
    assert job is not None
    job.user_id = "u1"
    job.request = {
        "model": "kling-v3",
        "_capabilities": {
            "providerResolutionMap": {"720p": "720P"},
            "providerOmitFields": ["generate_audio", "watermark", "return_last_frame"],
        },
    }
    request = VideoGenerationCreate(prompt="测试", model="kling-v3", generate_audio=False)

    task_id, _, _, _ = await media_seedance._submit_seedance_video(request, job, [])

    assert task_id == "cgt-kling-1"
    assert "generate_audio" not in captured
    assert "watermark" not in captured
    assert "return_last_frame" not in captured
    assert captured["model"] == "kling-v3"
    assert captured["resolution"] == "720P"


async def test_kling_model_uses_native_provider_protocol(client, monkeypatch) -> None:
    import httpx

    from app.jobs import jobs as job_manager
    from app.schemas import VideoGenerationCreate

    captured: dict = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, *, headers, json):
            captured.update({"url": url, "headers": headers, "payload": json})
            return httpx.Response(
                200,
                json={"code": 0, "message": "success", "data": {"task_id": "kling-task-1", "task_status": "submitted"}},
                request=httpx.Request("POST", url),
            )

    async def fake_poll(_base, _headers, job):
        assert job.provider == "yinghe-kling"
        return {
            "task_id": "kling-task-1",
            "task_status": "succeed",
            "task_result": {"videos": [{"url": "https://cdn.test/kling.mp4", "duration": "4"}]},
        }

    async def fake_store(job, task):
        return {"provider": job.provider, "providerTaskId": task["task_id"]}

    monkeypatch.setattr(media_protocols, "_video_config", lambda: ("https://api-aigc.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(media_kling, "_poll_kling", fake_poll)
    monkeypatch.setattr(media_kling, "_store_kling_result", fake_store)

    _insert_job("job-kling-native", kind="video")
    job = await job_manager.get("job-kling-native")
    assert job is not None
    job.user_id = "u1"
    job.request = {
        "model": "kling-v3",
        "_providerModelId": "kling-v3",
        "_capabilities": {"providerProtocol": "kling-native"},
    }
    request = VideoGenerationCreate(
        prompt="春日公园",
        model="kling-v3",
        duration=4,
        resolution="720p",
        ratio="16:9",
        generate_audio=False,
    )

    result = await media_generation.generate_video(request, job)

    assert result == {"provider": "yinghe-kling", "providerTaskId": "kling-task-1"}
    assert captured["url"] == "https://api-aigc.test/video/generation/tasks"
    assert captured["payload"] == {
        "model_name": "kling-v3",
        "prompt": "春日公园",
        "duration": 4.0,
        "mode": "std",
        "aspect_ratio": "16:9",
        "sound": "off",
        "cfg_scale": 0.5,
    }


async def test_wan_model_uses_nested_native_provider_protocol(client, monkeypatch) -> None:
    import httpx

    from app.jobs import jobs as job_manager
    from app.schemas import VideoGenerationCreate

    captured: dict = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, *, headers, json):
            captured.update({"url": url, "headers": headers, "payload": json})
            return httpx.Response(
                200,
                json={"code": 200, "msg": "操作成功", "data": {"taskId": "wan-task-1", "status": "PENDING"}},
                request=httpx.Request("POST", url),
            )

    async def fake_poll(_base, _headers, job):
        assert job.provider == "yinghe-wan"
        return {"taskId": "wan-task-1", "status": "SUCCESS", "resultUrl": "https://cdn.test/wan.mp4"}

    async def fake_store(job, task):
        return {"provider": job.provider, "providerTaskId": task["taskId"]}

    monkeypatch.setattr(media_protocols, "_video_config", lambda: ("https://api-aigc.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(media_wan, "_poll_wan", fake_poll)
    monkeypatch.setattr(media_wan, "_store_wan_result", fake_store)

    _insert_job("job-wan-native", kind="video")
    job = await job_manager.get("job-wan-native")
    assert job is not None
    job.user_id = "u1"
    job.request = {
        "model": "wan3.0-video-prime",
        "_providerModelId": "wan3.0-video-prime",
        "_capabilities": {
            "providerProtocol": "wan-native",
            "providerResolutionMap": {"720p": "720P"},
        },
    }
    request = VideoGenerationCreate(
        prompt="人物自然转身",
        model="wan3.0-video-prime",
        duration=5,
        resolution="720p",
        ratio="16:9",
        image_urls=["https://cdn.test/person.png"],
        video_urls=["https://cdn.test/motion.mp4"],
        audio_urls=["https://cdn.test/music.mp3"],
        generate_audio=True,
    )

    result = await media_generation.generate_video(request, job)

    assert result == {"provider": "yinghe-wan", "providerTaskId": "wan-task-1"}
    assert captured["url"] == "https://api-aigc.test/video/generation/tasks"
    assert captured["payload"] == {
        "model": "wan3.0-video-prime",
        "input": {
            "prompt": "人物自然转身",
            "media": [
                {"type": "reference_image", "url": "https://cdn.test/person.png"},
                {"type": "reference_video", "url": "https://cdn.test/motion.mp4"},
                {"type": "reference_audio", "url": "https://cdn.test/music.mp3"},
            ],
        },
        "parameters": {
            "resolution": "720P",
            "ratio": "16:9",
            "duration": 5,
            "audio": True,
            "watermark": False,
        },
    }


def test_wan_first_last_frames_do_not_mix_reference_media() -> None:
    from app.schemas import VideoGenerationCreate

    request = VideoGenerationCreate(
        prompt="从首帧过渡到尾帧",
        image_urls=["https://cdn.test/first.png", "https://cdn.test/last.png"],
        video_urls=["https://cdn.test/ignored.mp4"],
        h3_mode="first_last",
    )

    assert media_wan._wan_media(request) == [
        {"type": "first_frame", "url": "https://cdn.test/first.png"},
        {"type": "last_frame", "url": "https://cdn.test/last.png"},
    ]


async def test_general_character_video_retries_without_reference_on_real_person_block(monkeypatch) -> None:
    from app.jobs import Job
    from app.schemas import VideoGenerationCreate

    submitted: list[list[dict]] = []

    class Response:
        def __init__(self, task_id: str):
            self._task_id = task_id

        def raise_for_status(self):
            return None

        def json(self):
            return {"id": self._task_id}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url, *, headers, json):
            submitted.append(json["content"])
            return Response(f"video-{len(submitted)}")

    async def fake_set_provider_task(job, _provider, task_id, **_kwargs):
        job.provider_task_id = task_id

    polls = 0

    async def fake_poll(*_args, **_kwargs):
        nonlocal polls
        polls += 1
        if polls == 1:
            raise media_errors.ProviderError("输入参考图疑似包含真实人物")
        return {"content": {"video_url": "https://upstream.test/result.mp4"}}

    async def fake_store(_job, task_id, _data, _created):
        return {"providerTaskId": task_id}

    monkeypatch.setattr(media_protocols, "_video_config", lambda: ("https://api.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kwargs: Client())
    monkeypatch.setattr(job_service.jobs, "mark_provider_submitting", lambda _job: asyncio.sleep(0))
    monkeypatch.setattr(job_service.jobs, "set_provider_task", fake_set_provider_task)
    monkeypatch.setattr(media_polling, "_poll_scheduled", fake_poll)
    monkeypatch.setattr(media_seedance, "_store_video_result", fake_store)
    request = VideoGenerationCreate(prompt="人物走在街道", image_urls=["https://tos.test/scene-with-person.png"])
    job = Job(id="job-general-fallback", kind="video", request={"_generalCharacterTextFallback": True})

    result = await media_generation.generate_video(request, job)

    assert len(submitted) == 2
    assert [item["type"] for item in submitted[0]] == ["text", "image_url"]
    assert [item["type"] for item in submitted[1]] == ["text"]
    assert result["referenceFallback"] == "text-to-video-real-person-policy"


@pytest.mark.parametrize(
    ("mode", "images", "identity", "expected"),
    [
        ("auto", [], False, {}),
        ("auto", ["https://cdn.test/scene.jpg"], False, {"image": "https://cdn.test/scene.jpg"}),
        ("first_frame", ["https://cdn.test/scene.jpg"], False, {"image": "https://cdn.test/scene.jpg"}),
        ("first_last", ["https://cdn.test/a.jpg", "https://cdn.test/b.jpg"], False, {"image": "https://cdn.test/a.jpg", "image_tail": "https://cdn.test/b.jpg"}),
    ],
)
def test_kling_explicit_frame_contract(mode, images, identity, expected):
    from app.media_providers.kling import kling_image_inputs
    from app.schemas import VideoGenerationCreate

    request = VideoGenerationCreate(prompt="test", image_urls=images, h3_mode=mode)
    assert kling_image_inputs(request, identity_reference=identity) == expected


@pytest.mark.parametrize(
    ("mode", "images", "identity"),
    [
        ("auto", ["https://cdn.test/identity-card.jpg"], True),
        ("reference", ["https://cdn.test/person.jpg"], False),
        ("auto", ["https://cdn.test/a.jpg", "https://cdn.test/b.jpg"], False),
        ("first_last", ["https://cdn.test/a.jpg"], False),
    ],
)
def test_kling_does_not_silently_turn_identity_or_reference_images_into_frames(mode, images, identity):
    from app.media_providers.errors import ProviderError
    from app.media_providers.kling import kling_image_inputs
    from app.schemas import VideoGenerationCreate

    with pytest.raises(ProviderError):
        kling_image_inputs(VideoGenerationCreate(prompt="test", image_urls=images, h3_mode=mode), identity_reference=identity)
