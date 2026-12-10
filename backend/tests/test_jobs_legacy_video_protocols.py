from __future__ import annotations

import httpx
import pytest

from app import jobs as job_service
from app import storage
from app.media_providers import errors as media_errors
from app.media_providers import generation as media_generation
from app.media_providers import happyhorse as media_happyhorse
from app.media_providers import protocols as media_protocols
from app.media_providers import recovery as media_recovery
from app.media_providers import toapis as media_toapis
from app.media_providers import yseeai as media_yseeai


@pytest.mark.asyncio
async def test_veo_uses_yseeai_unified_video_contract(monkeypatch) -> None:
    import httpx

    from app.jobs import Job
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
            captured.update(url=url, headers=headers, payload=json)
            return httpx.Response(200, json={"code": 200, "data": {"id": "veo-task-1"}}, request=httpx.Request("POST", url))

    async def noop(*_args, **_kwargs):
        return None

    async def set_task(job, provider, task_id, **_kwargs):
        job.provider = provider
        job.provider_task_id = task_id

    async def poll(*_args, **_kwargs):
        return {"status": "succeeded", "video_url": "https://cdn.test/veo.mp4"}

    async def store(job, task):
        return {"provider": "yseeai", "providerTaskId": job.provider_task_id, "sourceUrl": task["video_url"]}

    monkeypatch.setattr(media_protocols, "_yseeai_config", lambda: ("https://api-aigc.yseeai.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(job_service.jobs, "mark_provider_submitting", noop)
    monkeypatch.setattr(job_service.jobs, "set_provider_task", set_task)
    monkeypatch.setattr(media_yseeai, "_poll_gemini_omni", poll)
    monkeypatch.setattr(media_yseeai, "_store_gemini_omni_result", store)
    job = Job(id="job-veo", kind="video", user_id="u1", request={"_providerModelId": "veo-3.1-generate-preview"})
    request = VideoGenerationCreate(
        prompt="测试",
        model="veo-3.1-generate-preview",
        image_urls=["https://cdn.test/ref.jpg"],
        ratio="9:16",
        resolution="4k",
        duration=8,
    )

    result = await media_yseeai.generate_veo_video(request, job)

    assert captured["url"] == "https://api-aigc.yseeai.test/video/generation/tasks"
    assert captured["payload"] == {
        "model": "veo-3.1-generate-preview",
        "prompt": "测试",
        "images": ["https://cdn.test/ref.jpg"],
        "duration": 8,
        "size": "2160x3840",
        "resolution": "4k",
        "metadata": {"aspectRatio": "9:16", "resolution": "4k"},
    }
    assert job.provider == "yseeai-unified"
    assert result["providerTaskId"] == "veo-task-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("images", "identity_indices", "task"),
    [
        ([], [], "text_to_video"),
        (["https://cdn.test/a.jpg"], [], "image_to_video"),
        (["https://cdn.test/a.jpg"], [1], "reference_to_video"),
        (["https://cdn.test/a.jpg", "https://cdn.test/b.jpg"], [1, 2], "reference_to_video"),
    ],
)
async def test_gemini_omni_uses_top_level_prompt_and_reference_task(client, monkeypatch, images, identity_indices, task) -> None:
    import base64
    import io

    import httpx
    from PIL import Image

    from app.jobs import Job
    from app.schemas import VideoGenerationCreate

    captured: dict = {}
    downloaded = []
    image_bytes = {}
    for index, url in enumerate(images):
        buffer = io.BytesIO()
        Image.new("RGB", (2, 2), (index * 100, 0, 0)).save(buffer, format="PNG")
        image_bytes[url] = buffer.getvalue()

    async def download(url, *, max_bytes):
        assert max_bytes == 20 * 1024 * 1024
        downloaded.append(url)
        return url, image_bytes[url], "application/octet-stream"

    monkeypatch.setattr(storage, "download_public_url", download)

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, *, headers, json):
            captured.update(url=url, payload=json)
            return httpx.Response(200, json={"code": 0, "data": {"task_id": "omni-task-1"}}, request=httpx.Request("POST", url))

    async def noop(*_args, **_kwargs):
        return None

    async def set_task(job, provider, task_id, **_kwargs):
        job.provider = provider
        job.provider_task_id = task_id

    async def poll(*_args, **_kwargs):
        return {"status": "completed", "output": {"video_url": "https://cdn.test/omni.mp4"}}

    async def store(job, task):
        return {"provider": "yseeai", "providerTaskId": job.provider_task_id, "sourceUrl": task["output"]["video_url"]}

    monkeypatch.setattr(media_protocols, "_yseeai_config", lambda: ("https://api-aigc.yseeai.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(job_service.jobs, "mark_provider_submitting", noop)
    monkeypatch.setattr(job_service.jobs, "set_provider_task", set_task)
    monkeypatch.setattr(media_yseeai, "_poll_gemini_omni", poll)
    monkeypatch.setattr(media_yseeai, "_store_gemini_omni_result", store)
    job = Job(id="job-omni", kind="video", user_id="u1", request={"_providerModelId": "gemini-omni-flash-preview", "_identityReferenceIndices": identity_indices})
    request = VideoGenerationCreate(
        prompt="测试",
        model="gemini-omni-flash-preview",
        image_urls=images,
        ratio="16:9",
        resolution="720p",
        duration=8,
    )

    await media_yseeai.generate_gemini_omni_video(request, job)

    assert captured["payload"] == {
        "model": "gemini-omni-flash-preview",
        "prompt": "测试",
        **({"images": ["data:image/png;base64," + base64.b64encode(image_bytes[url]).decode("ascii") for url in images]} if images else {}),
        "duration": 8,
        "metadata": {"aspect_ratio": "16:9", "task": task},
    }
    assert downloaded == images
    assert request.image_urls == images
    assert job.provider == "yseeai-omni"

    assert job.request["_providerRequest"] == captured["payload"]


@pytest.mark.asyncio
async def test_grok_video_uses_toapis_reference_contract(monkeypatch) -> None:
    import httpx

    from app.jobs import Job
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
            captured.update(url=url, headers=headers, payload=json)
            return httpx.Response(200, json={"id": "grok-task-1", "status": "queued"}, request=httpx.Request("POST", url))

    async def noop(*_args, **_kwargs):
        return None

    async def set_task(job, provider, task_id, **_kwargs):
        job.provider = provider
        job.provider_task_id = task_id

    async def poll(*_args, **_kwargs):
        return {"status": "completed", "result": {"data": [{"url": "https://files.test/grok.mp4"}]}}

    async def store(job, task):
        return {"provider": "toapis", "providerTaskId": job.provider_task_id, "sourceUrl": task["result"]["data"][0]["url"]}

    monkeypatch.setattr(media_protocols, "_toapis_config", lambda: ("https://toapis.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(job_service.jobs, "mark_provider_submitting", noop)
    monkeypatch.setattr(job_service.jobs, "set_provider_task", set_task)
    monkeypatch.setattr(media_toapis, "_poll_toapis_video", poll)
    monkeypatch.setattr(media_toapis, "_store_toapis_video_result", store)
    job = Job(id="job-grok", kind="video", user_id="u1", request={"model": "grok-video-1.5"})
    request = VideoGenerationCreate(
        prompt="测试",
        model="grok-video-1.5",
        image_urls=["https://cdn.test/a.jpg", "https://cdn.test/b.jpg"],
        ratio="16:9",
        resolution="720p",
        duration=8,
    )

    result = await media_toapis.generate_toapis_grok_video(request, job)

    assert captured["url"] == "https://toapis.test/v1/videos/generations"
    assert captured["payload"] == {
        "model": "grok-video-1.5",
        "prompt": "测试",
        "video_generation_mode": "reference_images_to_video",
        "reference_images": ["https://cdn.test/a.jpg", "https://cdn.test/b.jpg"],
        "duration": 8,
        "resolution": "720p",
        "aspect_ratio": "16:9",
        "client_business_id": "job-grok",
    }
    assert job.provider == "toapis-grok"
    assert result["providerTaskId"] == "grok-task-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "images", "resolution", "expected_extra"),
    [
        ("viduq3-turbo", [], "540p", {"aspect_ratio": "16:9"}),
        ("viduq3-pro", ["https://cdn.test/a.jpg"], "720p", {"image_urls": ["https://cdn.test/a.jpg"]}),
        ("viduq3", ["https://cdn.test/a.jpg", "https://cdn.test/b.jpg"], "720p", {"image_urls": ["https://cdn.test/a.jpg", "https://cdn.test/b.jpg"]}),
    ],
)
async def test_viduq3_uses_toapis_contract(monkeypatch, model, images, resolution, expected_extra) -> None:
    import httpx

    from app.jobs import Job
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
            captured.update(url=url, headers=headers, payload=json)
            return httpx.Response(200, json={"id": "vidu-task-1", "status": "queued"}, request=httpx.Request("POST", url))

    async def noop(*_args, **_kwargs):
        return None

    async def set_task(job, provider, task_id, **_kwargs):
        job.provider = provider
        job.provider_task_id = task_id

    async def poll(*_args, **_kwargs):
        return {"status": "completed", "result": {"data": [{"url": "https://files.test/vidu.mp4"}]}}

    async def store(job, task):
        return {"provider": "toapis", "providerTaskId": job.provider_task_id, "sourceUrl": task["result"]["data"][0]["url"]}

    monkeypatch.setattr(media_protocols, "_toapis_config", lambda: ("https://toapis.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(job_service.jobs, "mark_provider_submitting", noop)
    monkeypatch.setattr(job_service.jobs, "set_provider_task", set_task)
    monkeypatch.setattr(media_toapis, "_poll_toapis_video", poll)
    monkeypatch.setattr(media_toapis, "_store_toapis_video_result", store)
    job = Job(id=f"job-{model}", kind="video", user_id="u1", request={"model": model, "_providerModelId": model})
    request = VideoGenerationCreate(
        prompt="测试",
        model=model,
        image_urls=images,
        ratio="16:9",
        resolution=resolution,
        duration=4,
        generate_audio=False,
    )

    result = await media_toapis.generate_toapis_viduq3_video(request, job)

    assert captured["url"] == "https://toapis.test/v1/videos/generations"
    assert captured["payload"] == {
        "model": model,
        "prompt": "测试",
        "duration": 4,
        "resolution": resolution,
        "audio": False,
        "client_business_id": f"job-{model}",
        **expected_extra,
    }
    assert job.provider == "toapis-viduq3"
    assert result["providerTaskId"] == "vidu-task-1"


@pytest.mark.parametrize(
    ("model", "images", "expected_input", "expect_ratio"),
    [
        ("happyhorse-1.1-t2v", [], {"prompt": "测试"}, True),
        (
            "happyhorse-1.1-i2v",
            ["https://cdn.test/first.jpg"],
            {"prompt": "测试", "media": [{"type": "first_frame", "url": "https://cdn.test/first.jpg"}]},
            False,
        ),
        (
            "happyhorse-1.1-r2v",
            ["https://cdn.test/a.jpg", "https://cdn.test/b.jpg"],
            {
                "prompt": "测试",
                "media": [
                    {"type": "reference_image", "url": "https://cdn.test/a.jpg"},
                    {"type": "reference_image", "url": "https://cdn.test/b.jpg"},
                ],
            },
            True,
        ),
    ],
)
async def test_happyhorse_11_models_use_native_contract(monkeypatch, model, images, expected_input, expect_ratio) -> None:
    import httpx

    from app.jobs import Job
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
            captured.update(url=url, headers=headers, payload=json)
            return httpx.Response(
                200,
                json={"code": 200, "msg": "操作成功", "data": {"taskId": "happyhorse-task-1", "status": "PENDING"}},
                request=httpx.Request("POST", url),
            )

    async def noop(*_args, **_kwargs):
        return None

    async def set_task(job, provider, task_id, **_kwargs):
        job.provider = provider
        job.provider_task_id = task_id

    async def poll(*_args, **_kwargs):
        return {"taskId": "happyhorse-task-1", "status": "SUCCESS", "resultUrl": "https://cdn.test/result.mp4"}

    async def store(job, task):
        return {"provider": "yinghe", "providerTaskId": job.provider_task_id, "sourceUrl": task["resultUrl"]}

    monkeypatch.setattr(media_protocols, "_video_config", lambda: ("https://api-aigc.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(job_service.jobs, "mark_provider_submitting", noop)
    monkeypatch.setattr(job_service.jobs, "set_provider_task", set_task)
    monkeypatch.setattr(media_happyhorse, "_poll_happyhorse", poll)
    monkeypatch.setattr(media_happyhorse, "_store_happyhorse_result", store)
    job = Job(
        id="job-happyhorse",
        kind="video",
        user_id="u1",
        request={
            "model": model,
            "_providerModelId": model,
            "_capabilities": {"providerProtocol": "happyhorse-native", "providerResolutionMap": {"720p": "720P"}},
        },
    )
    request = VideoGenerationCreate(
        prompt="测试",
        model=model,
        image_urls=images,
        ratio="16:9",
        resolution="720p",
        duration=4,
        watermark=False,
        generate_audio=False,
    )

    result = await media_generation.generate_video(request, job)

    assert captured["url"] == "https://api-aigc.test/video/generation/tasks"
    assert captured["headers"]["X-DashScope-Async"] == "enable"
    assert captured["payload"]["model"] == model
    assert captured["payload"]["input"] == expected_input
    assert captured["payload"]["parameters"] == {
        "resolution": "720P",
        "duration": 4,
        "watermark": False,
        **({"ratio": "16:9"} if expect_ratio else {}),
    }
    assert job.provider == "yinghe-happyhorse"
    assert result["providerTaskId"] == "happyhorse-task-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["download", "invalid_image"])
async def test_gemini_image_conversion_fails_before_provider_submission(monkeypatch, failure):
    from app.jobs import Job
    from app.schemas import VideoGenerationCreate

    async def download(*args, **kwargs):
        if failure == "download":
            raise ValueError("远程文件超过允许大小")
        return args[0], b"not an image", "image/jpeg"

    async def forbidden(*args, **kwargs):
        pytest.fail("Must not submit a generation when image conversion fails")

    monkeypatch.setattr(media_protocols, "_yseeai_config", lambda: ("https://provider.test", {}))
    monkeypatch.setattr(storage, "download_public_url", download)
    monkeypatch.setattr(job_service.jobs, "mark_provider_submitting", forbidden)
    job = Job(id="conversion-failure", kind="video", user_id="u1", request={})
    request = VideoGenerationCreate(prompt="test", model="gemini-omni-flash-preview", image_urls=["https://cdn.test/a.jpg"])
    with pytest.raises((ValueError, media_errors.ProviderError)):
        await media_yseeai.generate_gemini_omni_video(request, job)
    assert job.provider_task_id is None


@pytest.mark.asyncio
async def test_gemini_existing_image_data_url_is_preserved(monkeypatch):

    async def forbidden(*args, **kwargs):
        pytest.fail("Existing data URLs must not be downloaded")

    monkeypatch.setattr(storage, "download_public_url", forbidden)
    value = "data:image/jpeg;base64,aGVsbG8="
    assert await media_yseeai._gemini_omni_image_data_url(value) == value


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["generate", "resume", "store"])
@pytest.mark.parametrize(
    ("provider", "snapshot"),
    [
        ("retired-provider", {}),
        (None, {"_provider": "retired-provider", "_providerModelId": "MiniMax-H3"}),
        ("yinghe", {"_capabilities": {"providerCode": "retired-provider"}}),
        (None, {"_capabilities": {"providerProtocol": "retired-protocol"}}),
    ],
)
async def test_unsupported_media_source_never_falls_back_to_another_supplier(monkeypatch, operation, provider, snapshot):
    from app.jobs import Job
    from app.schemas import VideoGenerationCreate

    def forbidden(*args, **kwargs):
        pytest.fail("Unsupported sources must fail before contacting any supplier")

    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    monkeypatch.setattr(media_protocols, "_video_config", forbidden)
    job = Job(id="retired-job", kind="video", provider=provider, provider_task_id="original-task", request=snapshot)
    with pytest.raises(media_errors.ProviderError, match="不受支持"):
        if operation == "generate":
            await media_generation.generate_video(VideoGenerationCreate(prompt="test"), job)
        elif operation == "resume":
            await media_recovery.resume_generation(job)
        else:
            await media_recovery.store_provider_result(job, {"status": "succeeded"})
    assert job.provider == provider
    assert job.provider_task_id == "original-task"


@pytest.mark.asyncio
async def test_query_unsupported_supplier_never_uses_default_channel(monkeypatch):

    def forbidden(*args, **kwargs):
        pytest.fail("Unsupported supplier must not be queried")

    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    with pytest.raises(media_errors.ProviderError, match="不受支持"):
        await media_recovery.query_provider_task("video", "old-task", "retired-provider")
