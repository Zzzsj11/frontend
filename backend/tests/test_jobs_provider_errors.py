from __future__ import annotations

import asyncio

import pytest

from app.media_providers import errors as media_errors
from app.media_providers import generation as media_generation
from app.media_providers import polling as media_polling
from app.media_providers import seedance as media_seedance


def test_raise_for_status_translates_aigc_error_codes() -> None:
    import httpx

    from app.media_providers.errors import ProviderError, _raise_for_status

    def make_response(status: int, payload: dict | None) -> httpx.Response:
        request = httpx.Request("POST", "https://provider.test/tasks")
        if payload is None:
            return httpx.Response(status, content=b"<html>bad gateway</html>", request=request)
        return httpx.Response(status, json=payload, request=request)

    # 命中映射：额度耗尽翻译为可执行的友好提示
    with pytest.raises(ProviderError, match="视频生成额度已用尽"):
        _raise_for_status(make_response(400, {"code": 500, "msg": "task failed", "data": {"code": "VID-4030"}}))
    with pytest.raises(ProviderError, match="图片生成额度已用尽"):
        _raise_for_status(make_response(403, {"msg": "denied", "data": {"code": "IMG-4030"}}))
    # 未命中映射：透传供应商 msg
    with pytest.raises(ProviderError, match="内容审核未通过"):
        _raise_for_status(make_response(400, {"msg": "内容审核未通过", "data": {"code": "VID-9999"}}))
    # body 非 JSON：回退为 HTTP 状态错误描述
    with pytest.raises(ProviderError):
        _raise_for_status(make_response(502, None))
    # error/message 结构的错误正文必须保留，方便定位必现的参数 400。
    with pytest.raises(ProviderError, match=r'duration is invalid.*供应商响应.*"code":"InvalidParameter".*"field":"duration"'):
        _raise_for_status(
            make_response(
                400,
                {"error": {"code": "InvalidParameter", "message": "duration is invalid", "field": "duration"}},
            )
        )
    # 上游若意外回显凭证，落库前必须脱敏。
    with pytest.raises(ProviderError, match=r'"token":"\*\*\*"'):
        _raise_for_status(make_response(400, {"message": "bad request", "token": "secret-value"}))
    # 2xx 正常返回不抛错
    _raise_for_status(make_response(200, {"code": 200, "data": {}}))


def test_translate_provider_error_english_to_chinese() -> None:
    from app.media_providers.errors import translate_provider_error

    # 真实人物合规拦截：翻译为中文，并保留请求 ID 便于排查
    translated = translate_provider_error(
        "The request failed because the input image 'content[1]' 'content[2]' may contain real person. Request id: 0217865195574823472b452131530d7d1d28285be3fe78b7e1984"
    )
    assert "疑似包含真实人物" in translated
    assert "请求ID：0217865195574823472b452131530d7d1d28285be3fe78b7e1984" in translated
    # 大小写不敏感
    assert "疑似包含真实人物" in translate_provider_error("image MAY CONTAIN REAL PERSON")
    # 内容合规拦截
    assert "安全合规校验" in translate_provider_error("Content violated our usage policy, request rejected")
    # 密钥问题
    assert "接口密钥无效" in translate_provider_error("Invalid API key")
    # 无请求 ID 的英文消息，不带中文前缀，原样返回
    assert translate_provider_error("unknown provider hiccup") == "unknown provider hiccup"
    # 中文消息透传，不做二次包装
    assert translate_provider_error("内容审核未通过") == "内容审核未通过"
    # 空消息透传
    assert translate_provider_error("") == ""


def test_non_json_provider_error_redacts_credentials() -> None:
    import httpx

    from app.media_providers.errors import ProviderSubmissionUncertainError, _raise_for_status

    response = httpx.Response(
        500,
        request=httpx.Request("POST", "https://provider.test/tasks"),
        text="upstream Bearer secret-token-value sk_exampleSecret12345?token=signed-value",
    )
    with pytest.raises(ProviderSubmissionUncertainError) as captured:
        _raise_for_status(response)
    message = str(captured.value)
    assert "secret-token-value" not in message
    assert "exampleSecret12345" not in message
    assert "signed-value" not in message
    assert "***" in message


def test_poll_translates_fail_reason() -> None:
    """视频任务 FAILED 的 failReason 为英文时，落到 job.error 前应翻译为中文。"""
    import httpx

    from app.jobs import Job
    from app.media_providers.errors import ProviderError
    from app.media_providers.polling import _poll

    async def scenario() -> str:
        calls = {"n": 0}

        class FakeClient:
            async def get(self, url: str, headers: dict[str, str]) -> httpx.Response:
                calls["n"] += 1
                if calls["n"] == 1:
                    return httpx.Response(
                        200,
                        json={"code": 200, "data": {"status": "RUNNING", "progress": 50}},
                        request=httpx.Request("GET", url),
                    )
                return httpx.Response(
                    200,
                    json={
                        "code": 200,
                        "data": {
                            "status": "FAILED",
                            "failReason": "The request failed because the input image 'content[1]' may contain real person. Request id: abc123456789",
                        },
                    },
                    request=httpx.Request("GET", url),
                )

        job = Job(id="poll-translate-test", kind="video", user_id="u1", request={})
        try:
            await _poll(FakeClient(), "https://provider.test/tasks/t1", {}, job, timeout_seconds=3600, interval_seconds=0.01)
        except ProviderError as exc:
            return str(exc)
        raise AssertionError("expected ProviderError")

    import asyncio

    message = asyncio.run(scenario())
    assert "疑似包含真实人物" in message
    assert "请求ID：abc123456789" in message


def test_poll_translates_seedance_error() -> None:
    """V3 Seedance 报文（无 code 包装）：failed 时从 error.message 取失败原因并翻译为中文。"""
    import httpx

    from app.jobs import Job
    from app.media_providers.errors import ProviderError
    from app.media_providers.polling import _poll

    async def scenario() -> str:
        calls = {"n": 0}

        class FakeClient:
            async def get(self, url: str, headers: dict[str, str]) -> httpx.Response:
                calls["n"] += 1
                if calls["n"] == 1:
                    return httpx.Response(200, json={"id": "cgt-1", "status": "running"}, request=httpx.Request("GET", url))
                return httpx.Response(
                    200,
                    json={
                        "id": "cgt-1",
                        "status": "failed",
                        "error": {"message": "The request failed because the input image 'content[1]' may contain real person. Request id: def987654321"},
                    },
                    request=httpx.Request("GET", url),
                )

        job = Job(id="poll-v3-translate-test", kind="video", user_id="u1", request={})
        try:
            await _poll(FakeClient(), "https://provider.test/v3/video/tasks/cgt-1", {}, job, timeout_seconds=3600, interval_seconds=0.01)
        except ProviderError as exc:
            return str(exc)
        raise AssertionError("expected ProviderError")

    import asyncio

    message = asyncio.run(scenario())
    assert "疑似包含真实人物" in message
    assert "请求ID：def987654321" in message


@pytest.mark.parametrize(
    ("code", "reason", "stage", "label"),
    [
        ("InputTextSensitiveContentDetected", "The input text 'content[0]' may contain sensitive information. Request id: req-123", "input", "输入提示词"),
        ("OutputVideoSensitiveContentDetected", "The output video may contain sensitive information. Request id: req-123", "output", "生成结果"),
        ("InputImageSensitiveContentDetected", "Sensitive information. Request id: req-123", "input", "输入提示词或素材"),
        ("", "The output video may contain sensitive information. Request id: req-123", "output", "生成结果"),
    ],
)
def test_task_moderation_preserves_stage_and_diagnostics(code, reason, stage, label):
    from app.media_providers.errors import ProviderModerationError, _task_failure

    error = _task_failure({"error": {"code": code, "message": reason}}, "FAILED")
    assert isinstance(error, ProviderModerationError)
    assert error.stage == stage
    assert label in str(error)
    assert "请求ID：req-123" in str(error)
    if code:
        assert code in str(error)


def test_generic_safety_failure_is_not_output_moderation():
    from app.media_providers.errors import ProviderModerationError, _task_failure

    error = _task_failure({"error": {"message": "Content violated our usage policy"}}, "FAILED")
    assert not isinstance(error, ProviderModerationError)


@pytest.mark.parametrize("code", ["InputTextSensitiveContentDetected", ""])
def test_input_or_unknown_moderation_never_resubmits(monkeypatch, code):
    from unittest.mock import AsyncMock

    from app.jobs import Job
    from app.schemas import VideoGenerationCreate

    submit = AsyncMock(return_value=("supplier-task", {}, "https://example.test", {}))
    failure = media_errors._task_failure({"error": {"code": code, "message": "Content violated our usage policy"}}, "FAILED")
    monkeypatch.setattr(media_seedance, "_submit_seedance_video", submit)
    monkeypatch.setattr(media_polling, "_poll_scheduled", AsyncMock(side_effect=failure))
    job = Job(id="moderation-test", kind="video", request={"_allowContentSafetyRetry": True})
    request = VideoGenerationCreate(prompt="普通音乐场景", model="doubao-seedance-2.0")
    with pytest.raises(media_errors.ProviderError):
        asyncio.run(media_generation.generate_video(request, job))
    assert submit.await_count == 1
    assert not job.request.get("_contentSafetyRetry")
