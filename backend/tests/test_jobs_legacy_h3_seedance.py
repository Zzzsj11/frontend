from __future__ import annotations

import asyncio

import httpx
import pytest

from app import jobs as job_service
from app import storage
from app.media_providers import archive as media_archive
from app.media_providers import direct_h3 as media_direct_h3
from app.media_providers import errors as media_errors
from app.media_providers import generation as media_generation
from app.media_providers import polling as media_polling
from app.media_providers import protocols as media_protocols
from app.media_providers import runninghub_h3 as media_runninghub_h3
from app.media_providers import seedance as media_seedance


def test_h3_video_provider_archives_output(monkeypatch) -> None:
    from app.jobs import Job
    from app.schemas import VideoGenerationCreate

    async def scenario() -> dict:
        submitted = {}

        async def fake_submit(**kwargs):
            submitted.update(kwargs)
            return {"taskId": "rh-h3-1", "status": "RUNNING"}

        async def fake_upload(_content: bytes, _filename: str):
            return {"fileName": "openapi/first-frame.png"}

        class FakeResponse:
            content = b"image"

            def raise_for_status(self):
                return None

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def get(self, _url):
                return FakeResponse()

        async def fake_query(_task_id: str):
            return {
                "taskId": "rh-h3-1",
                "status": "SUCCESS",
                "results": [{"url": "https://rh.test/h3.mp4", "outputType": "mp4"}],
                "usage": {"consumeCoins": "12"},
            }

        async def fake_set_provider_task(job, provider, task_id, **_kwargs):
            job.provider, job.provider_task_id = provider, task_id

        async def fake_mark_provider_submitting(job):
            job.phase = "submitting_provider"

        async def fake_progress(_job, _progress):
            return None

        async def fake_import(_url, _prefix, _filename):
            return "https://tos.test/h3.mp4"

        async def fake_cover(_url, _task_id, _user_id):
            return "https://tos.test/h3.jpg", "https://tos.test/h3-thumb.jpg"

        monkeypatch.setattr(media_runninghub_h3, "runninghub_submit_first_frame_task", fake_submit)
        monkeypatch.setattr(media_runninghub_h3, "runninghub_upload_media", fake_upload)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **_kwargs: FakeClient())
        monkeypatch.setattr(media_runninghub_h3, "runninghub_query_task", fake_query)
        monkeypatch.setattr(job_service.jobs, "set_provider_task", fake_set_provider_task)
        monkeypatch.setattr(job_service.jobs, "mark_provider_submitting", fake_mark_provider_submitting)
        monkeypatch.setattr(job_service.jobs, "update_progress", fake_progress)
        monkeypatch.setattr(storage, "import_remote", fake_import)
        monkeypatch.setattr(media_archive, "_video_first_frame", fake_cover)
        monkeypatch.setattr(media_polling, "H3_POLL_INTERVAL_SECONDS", 0)
        request = VideoGenerationCreate(
            prompt="故宫舞蹈",
            duration=5,
            ratio="16:9",
            resolution="720p",
            image_urls=["https://tos.test/person.jpg"],
            h3_mode="first_frame",
            model="minimax-h3-runninghub",
        )
        job = Job(
            id="job-h3",
            kind="video",
            user_id="user-1",
            request={
                "model": "minimax-h3-runninghub",
                "duration": 5,
                "ratio": "16:9",
                "image_urls": ["https://tos.test/person.jpg"],
                "_h3Mode": "first_frame",
                "_provider": "runninghub",
            },
        )
        result = await media_generation.generate_video(request, job)
        assert submitted["image"] == "openapi/first-frame.png"
        assert submitted["megapixels"] == 0.9
        return result

    result = asyncio.run(scenario())
    assert result["provider"] == "runninghub"
    assert result["videoUrl"] == "https://tos.test/h3.mp4"
    assert result["usage"] == {"consumeCoins": "12"}
    assert result["generationMode"] == "first_frame"


def test_direct_h3_video_uses_documented_contract_and_archives_output(monkeypatch) -> None:
    import httpx

    from app.jobs import Job
    from app.schemas import VideoGenerationCreate

    captured: dict = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, headers=None, json=None):
            captured.update(url=url, headers=headers, payload=json)
            return httpx.Response(200, json={"task_id": "direct-h3-1"}, request=httpx.Request("POST", url))

        async def get(self, url, headers=None):
            return httpx.Response(
                200,
                json={
                    "task": {
                        "id": "direct-h3-1",
                        "status": "succeeded",
                        "content": {"url": "https://upstream.test/h3.mp4"},
                        "resolution": "768P",
                        "ratio": "16:9",
                        "duration": 5,
                        "usage": {"total_seconds": 5, "input_image_count": 1},
                    }
                },
                request=httpx.Request("GET", url),
            )

    async def fake_mark(job):
        job.phase = "submitting_provider"

    async def fake_set(job, provider, task_id, **kwargs):
        job.provider, job.provider_task_id = provider, task_id
        job.idempotency_key = kwargs.get("idempotency_key")

    async def fake_progress(_job, _progress):
        return None

    async def fake_import(_url, _prefix, _filename):
        return "https://tos.test/h3.mp4"

    async def fake_cover(_url, _task_id, _user_id):
        return "https://tos.test/h3.jpg", "https://tos.test/h3-thumb.jpg"

    monkeypatch.setattr(media_protocols, "_video_config", lambda: ("https://aigc.test", {"Authorization": "Bearer test"}))
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(job_service.jobs, "mark_provider_submitting", fake_mark)
    monkeypatch.setattr(job_service.jobs, "set_provider_task", fake_set)
    monkeypatch.setattr(job_service.jobs, "update_progress", fake_progress)
    monkeypatch.setattr(storage, "import_remote", fake_import)
    monkeypatch.setattr(media_archive, "_video_first_frame", fake_cover)
    monkeypatch.setattr(media_polling, "H3_POLL_INTERVAL_SECONDS", 0)

    request = VideoGenerationCreate(
        prompt="故宫舞蹈",
        duration=5,
        ratio="16:9",
        resolution="720p",
        image_urls=["https://tos.test/person.jpg"],
        h3_mode="first_frame",
        model="minimax-h3",
    )
    job = Job(
        id="job-direct-h3",
        kind="video",
        user_id="user-1",
        request={"model": "minimax-h3", "_provider": "yinghe", "_providerModelId": "MiniMax-H3", "_h3Mode": "first_frame"},
    )
    result = asyncio.run(media_generation.generate_video(request, job))

    assert captured["url"] == "https://aigc.test/video/generation/tasks"
    assert captured["headers"]["Idempotency-Key"] == "job-direct-h3:h3:first_frame"
    assert captured["payload"]["model"] == "MiniMax-H3"
    assert captured["payload"]["resolution"] == "768P"
    assert captured["payload"]["content"][1]["role"] == "first_frame"
    assert result["provider"] == "yinghe-h3"
    assert result["videoUrl"] == "https://tos.test/h3.mp4"
    assert result["usage"]["total_seconds"] == 5


@pytest.mark.asyncio
async def test_seedance_create_retries_once_with_identical_idempotent_request(monkeypatch) -> None:
    import httpx

    from app.jobs import Job

    calls: list[tuple[str, dict, dict]] = []
    attempts: list[dict] = []

    class Client:
        async def post(self, url, *, headers, json):
            calls.append((url, dict(headers), dict(json)))
            if len(calls) == 1:
                raise httpx.ReadTimeout("response lost", request=httpx.Request("POST", url))
            return httpx.Response(200, json={"id": "recovered"}, request=httpx.Request("POST", url))

    async def record(job, **kwargs):
        attempts.append(kwargs)
        if kwargs.get("increment"):
            job.attempt += 1

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(job_service.jobs, "record_provider_attempt", record)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    job = Job(id="job-idempotent-recover", kind="video", idempotency_key="stable-key")
    response = await media_protocols._post_idempotent_video_create(
        Client(),
        "https://api.test/v3/video/tasks",
        headers={"Idempotency-Key": "stable-key"},
        payload={"model": "seedance", "content": [{"type": "text", "text": "safe"}]},
        job=job,
        provider="yinghe",
    )

    assert response.json()["id"] == "recovered"
    assert calls[0] == calls[1]
    assert [item["outcome"] for item in attempts] == ["uncertain_retrying", "idempotent_recovered"]
    assert job.attempt == 2


@pytest.mark.asyncio
async def test_seedance_create_stops_after_two_uncertain_attempts(monkeypatch) -> None:
    import httpx

    from app.jobs import Job

    calls = 0

    class Client:
        async def post(self, url, *, headers, json):
            nonlocal calls
            calls += 1
            raise httpx.ReadTimeout("still lost", request=httpx.Request("POST", url))

    async def no_op(*_args, **_kwargs):
        return None

    monkeypatch.setattr(job_service.jobs, "record_provider_attempt", no_op)
    monkeypatch.setattr(asyncio, "sleep", no_op)
    with pytest.raises(media_errors.ProviderSubmissionUncertainError, match="连续两次未返回确定结果"):
        await media_protocols._post_idempotent_video_create(
            Client(),
            "https://api.test/v3/video/tasks",
            headers={"Idempotency-Key": "stable-key"},
            payload={"model": "seedance"},
            job=Job(id="job-idempotent-fail", kind="video"),
            provider="yinghe",
        )
    assert calls == 2


@pytest.mark.asyncio
async def test_general_random_seedance_keeps_output_moderation_failure(monkeypatch) -> None:
    from app.jobs import Job
    from app.schemas import VideoGenerationCreate

    submitted: list[str] = []
    polls = 0

    async def submit(request, job, _image_urls):
        submitted.append(request.prompt)
        return f"provider-task-{len(submitted)}", {"id": f"provider-task-{len(submitted)}"}, "https://api.test", {}

    async def poll(*_args, **_kwargs):
        nonlocal polls
        polls += 1
        if polls == 1:
            raise media_errors._task_failure({"error": {"code": "OutputVideoSensitiveContentDetected", "message": "The output video may contain sensitive information"}}, "FAILED")
        return {"status": "succeeded", "content": {"video_url": "https://source.test/result.mp4"}}

    async def store(_job, task_id, _data, _created):
        return {"providerTaskId": task_id}

    async def record(job, **kwargs):
        if kwargs.get("increment"):
            job.attempt += 1

    monkeypatch.setattr(media_seedance, "_submit_seedance_video", submit)
    monkeypatch.setattr(media_polling, "_poll_scheduled", poll)
    monkeypatch.setattr(media_seedance, "_store_video_result", store)
    monkeypatch.setattr(job_service.jobs, "record_provider_attempt", record)
    request = VideoGenerationCreate(prompt="庄重明亮的公共节庆场景", model="doubao-seedance-2.0")
    job = Job(
        id="job-content-retry",
        kind="video",
        request={"_allowContentSafetyRetry": True, "_shotType": "character", "_shotIndex": 2},
    )

    with pytest.raises(media_errors.ProviderModerationError):
        await media_generation.generate_video(request, job)
    assert submitted == [request.prompt]
    assert job.attempt == 1


@pytest.mark.asyncio
async def test_seedance_does_not_retry_non_moderation_failure(monkeypatch) -> None:
    from app.jobs import Job
    from app.schemas import VideoGenerationCreate

    submitted = 0

    async def submit(_request, _job, _image_urls):
        nonlocal submitted
        submitted += 1
        return "provider-task-1", {}, "https://api.test", {}

    async def poll(*_args, **_kwargs):
        raise media_errors.ProviderError("upstream internal error")

    monkeypatch.setattr(media_seedance, "_submit_seedance_video", submit)
    monkeypatch.setattr(media_polling, "_poll_scheduled", poll)
    request = VideoGenerationCreate(prompt="普通城市街景")
    job = Job(id="job-no-content-retry", kind="video", request={"_allowContentSafetyRetry": True})

    with pytest.raises(media_errors.ProviderError, match="internal error"):
        await media_generation.generate_video(request, job)
    assert submitted == 1


def test_direct_h3_video_reports_tos_archive_stage_when_source_url_is_rejected(monkeypatch) -> None:
    from app.jobs import Job

    async def reject_insecure_url(_url, _prefix, _filename):
        raise ValueError("仅支持不含凭证的 HTTPS 公网地址")

    monkeypatch.setattr(storage, "import_remote", reject_insecure_url)
    job = Job(
        id="job-direct-h3-insecure-result",
        kind="video",
        user_id="user-1",
        provider="yinghe-h3",
        provider_task_id="direct-h3-insecure-result",
        request={"model": "minimax-h3", "duration": 12, "ratio": "16:9"},
    )
    task = {
        "id": "direct-h3-insecure-result",
        "status": "succeeded",
        "content": {"url": "http://upstream.test/h3.mp4"},
        "duration": 12,
        "ratio": "16:9",
    }

    with pytest.raises(
        media_errors.ProviderError,
        match="H3 已生成成功，但归档到 TOS 失败：供应商视频地址未通过下载安全校验",
    ):
        asyncio.run(media_direct_h3._store_direct_h3_result(job, task))
