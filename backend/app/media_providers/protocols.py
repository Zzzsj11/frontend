from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx

from app import config as app_config
from app import generation_context
from app.agent_attribution import current_agent_attribution, current_test_run_id
from app.jobs import Job, jobs
from app.media_providers import errors
from app.models import GenerationJobModel

SUPPORTED_MEDIA_PROVIDERS = frozenset(
    {
        "all-in-one",
        "yinghe",
        "yinghe-h3",
        "yinghe-wan",
        "yinghe-kling",
        "yinghe-happyhorse",
        "runninghub",
        "yseeai",
        "yseeai-omni",
        "yseeai-unified",
        "toapis",
        "toapis-grok",
        "toapis-viduq3",
    }
)


SUPPORTED_VIDEO_PROTOCOLS = frozenset(
    {"all-in-one", "toapis-image", "wan-native", "kling-native", "happyhorse-native", "veo-unified", "gemini-omni-unified", "grok-toapis", "viduq3-toapis"}
)


def validate_media_provider(provider: str | None) -> None:
    if provider and provider not in SUPPORTED_MEDIA_PROVIDERS:
        raise errors.ProviderError("该工单的供应商已不受支持，历史记录仅供查看，不能恢复或重新提交")


def validate_media_job_source(job: Job | GenerationJobModel) -> None:
    request = job.request or {}
    capabilities = request.get("_capabilities") or {}
    for provider in (job.provider, request.get("_provider"), capabilities.get("providerCode")):
        validate_media_provider(provider)
    protocol = capabilities.get("providerProtocol")
    if protocol and protocol not in SUPPORTED_VIDEO_PROTOCOLS:
        raise errors.ProviderError("该工单的供应商协议已不受支持，历史记录仅供查看，不能恢复或重新提交")


def _headers(api_key: str, *, x_api_key: bool = False) -> dict[str, str]:
    auth = {"x-api-key": api_key} if x_api_key else {"Authorization": f"Bearer {api_key}"}
    headers = {**auth, "Content-Type": "application/json", "Idempotency-Key": str(uuid.uuid4())}
    _, name, run = current_agent_attribution()
    if generation_context.current_agent() is not None:
        name, run = generation_context.current_agent() or ("", "")
    if run:
        headers.update({"X-Agent-Name": name or "code-agent", "X-Agent-Run-Id": run, "X-Test-Run-Id": current_test_run_id() or run})
    return headers


def _unwrap(body: dict[str, Any]) -> dict[str, Any]:
    # V3 Seedance 视频任务报文无 code/data 包装（官方格式），原样返回；
    # 素材接口与旧版任务接口均为 code/data 包装，且部分 V3 路由层错误也走包装（HTTP 200 + code=500）
    if "code" not in body:
        return body
    if body.get("code") != 200:
        raise errors.ProviderRejectedError(errors.translate_provider_error(body.get("msg") or f"上游接口返回错误：{body.get('code')}"))
    return body.get("data") or {}


def _usage(data: dict[str, Any]) -> dict[str, Any]:
    if isinstance(data.get("usage"), dict):
        return data["usage"]
    keys = ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens", "output_tokens", "outputTokens", "completion_tokens", "completionTokens", "total_tokens", "totalTokens")
    return {key: data[key] for key in keys if key in data}


def _image_config() -> tuple[str, dict[str, str]]:
    if app_config.settings.llm_channel == "all-in-one":
        raise errors.ProviderError("旧渠道已停用，请使用平台模型")
    if not app_config.settings.image_api_key:
        raise errors.ProviderError("IMAGE_API_KEY 未配置")
    return app_config.settings.image_api_base_url.rstrip("/"), _headers(app_config.settings.image_api_key, x_api_key=True)


def _video_config() -> tuple[str, dict[str, str]]:
    if app_config.settings.llm_channel == "all-in-one":
        raise errors.ProviderError("旧渠道已停用，请使用平台模型")
    if not app_config.settings.video_api_key:
        raise errors.ProviderError("VIDEO_API_KEY 未配置")
    return app_config.settings.video_api_base_url.rstrip("/"), _headers(app_config.settings.video_api_key)


def _yseeai_config() -> tuple[str, dict[str, str]]:
    if app_config.settings.llm_channel == "all-in-one":
        raise errors.ProviderError("旧渠道已停用，请使用平台模型")
    if not app_config.settings.yseeai_api_key:
        raise errors.ProviderError("YSEEAI_API_KEY 未配置")
    return app_config.settings.yseeai_api_base_url, _headers(app_config.settings.yseeai_api_key)


def _toapis_config() -> tuple[str, dict[str, str]]:
    if app_config.settings.llm_channel == "all-in-one":
        raise errors.ProviderError("旧渠道已停用，请使用平台模型")
    if not app_config.settings.toapis_api_key:
        raise errors.ProviderError("TOAPIS_API_KEY 未配置")
    return app_config.settings.toapis_api_base_url, _headers(app_config.settings.toapis_api_key)


async def _post_idempotent_video_create(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    job: Job,
    provider: str,
) -> httpx.Response:
    """Retry one uncertain Seedance create with the exact same idempotency key and body."""
    for submit_index in range(2):
        try:
            response = await client.post(url, headers=headers, json=payload)
            if submit_index:
                await jobs.record_provider_attempt(
                    job,
                    stage="create",
                    outcome="idempotent_recovered",
                    detail=f"{provider} 创建接口第二次返回确定结果",
                )
            return response
        except httpx.RequestError as exc:
            final = submit_index == 1
            await jobs.record_provider_attempt(
                job,
                stage="create",
                outcome="uncertain_failed" if final else "uncertain_retrying",
                detail=f"{type(exc).__name__}: {exc}",
                increment=not final,
            )
            if final:
                raise errors.ProviderSubmissionUncertainError(f"{provider} 创建接口连续两次未返回确定结果（{type(exc).__name__}）") from exc
            await asyncio.sleep(1)
    raise AssertionError("unreachable")
