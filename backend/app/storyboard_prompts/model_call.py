from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from app import config as app_config
from app import error_logging, generation_context
from app.llm_failover import choose_model, record_failure, record_success
from app.llm_policy import LlmContentPolicyError, TemporaryLlmError, UncertainLlmError, check_provider_text, completion_options, is_transient_error, retry_delay
from app.storyboard_prompts import contract


async def _call(
    client: generation_context.AsyncOpenAI,
    messages: list[dict[str, str]],
    max_tokens: int,
    *,
    usage_records: list[dict[str, Any]],
    operation: str,
    prompt_key: str = "",
    prompt_version: int = 0,
) -> str:
    """Bounded transient retries; every response (including overload text) is accounted for."""
    snapshot = [dict(message) for message in messages]
    configured_model = (
        (app_config.settings.general_outline_llm_model or app_config.settings.llm_model) if operation.startswith("general_story_outline") else app_config.settings.llm_model
    )
    max_attempts = 3
    if operation.startswith("general_story_outline"):
        # Share the budget with structural repair rounds; never multiply 3 transport x 3 schema retries.
        remaining = 5 - sum(str(record.get("operation", "")).startswith("general_story_outline") for record in usage_records)
        if remaining <= 0:
            raise TemporaryLlmError("大纲生成已达到 5 次调用上限，请稍后重试")
        max_attempts = min(max_attempts, remaining)
    for attempt in range(max_attempts):
        model = await choose_model(configured_model)
        started = time.perf_counter()
        text, usage, request_id = "", {}, None
        safe_retry = not model.endswith("-all-in-one")
        try:
            if model.endswith("-all-in-one"):
                from app.generation_context import current_job_id
                from app.llm_comparison import call_chat_model
                from app.text_recovery import platform_job_id, reconcile

                digest = hashlib.sha256(json.dumps([model, operation, messages], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:32]
                idem = f"mv-text-{current_job_id()}-{digest}-{attempt}" if current_job_id() else None
                try:
                    text, raw_usage, request_id = await call_chat_model(
                        model=model, protocol="openai", messages=messages, temperature=0.2, max_tokens=max_tokens, idempotency_key=idem
                    )
                except Exception as provider_error:
                    request_id = platform_job_id(provider_error)
                    if not is_transient_error(provider_error) and getattr(provider_error, "status_code", None) != 409:
                        raise
                    recovered = await reconcile(provider_error)
                    if recovered is None:
                        safe_retry = True
                        raise
                    text = recovered["choices"][0]["message"].get("content") or ""
                    raw_usage = recovered.get("usage") or {}

                usage = raw_usage.model_dump() if hasattr(raw_usage, "model_dump") else (raw_usage or {})
            else:
                response = await client.chat.completions.create(model=model, messages=messages, **completion_options(model, max_tokens))
                usage = contract._usage_dict(response)
                request_id = getattr(response, "id", None)
                text = response.choices[0].message.content or ""
            # 收到完整响应后，繁忙文案/空响应可在保留本次用量的前提下有限重试。
            safe_retry = True
            check_provider_text(text)
        except Exception as exc:
            usage = getattr(exc, "platform_usage", usage)
            request_id = getattr(exc, "platform_job_id", request_id)
            if not isinstance(exc, LlmContentPolicyError):
                await record_failure(model)
            usage_records.append(
                {
                    "operation": operation,
                    "model": model,
                    "status": "error",
                    "error": str(exc)[:2000],
                    "durationMs": round((time.perf_counter() - started) * 1000),
                    "requestMessages": snapshot,
                    "responseText": text,
                    "usage": usage,
                    "requestId": request_id or getattr(exc, "request_id", None),
                    "promptKey": prompt_key,
                    "promptVersion": prompt_version,
                }
            )
            if safe_retry and is_transient_error(exc) and not isinstance(exc, UncertainLlmError) and attempt < max_attempts - 1:
                if model.endswith("-all-in-one"):
                    from app.text_admission import cooldown

                    await cooldown()
                await retry_delay(exc, attempt)
                continue
            if isinstance(exc, UncertainLlmError):
                raise
            if is_transient_error(exc):
                raise TemporaryLlmError(f"文本模型暂不可用（已尝试 {attempt + 1} 次），请稍后重试") from exc
            await error_logging.log_background_error(
                path=f"/llm/{operation}", status_code=502, error_type="LLMCallError", message=f"LLM 调用失败（{operation}）：{type(exc).__name__}"
            )
            raise
        await record_success(model)
        usage_records.append(
            {
                "operation": operation,
                "model": model,
                "status": "ok",
                "durationMs": round((time.perf_counter() - started) * 1000),
                "requestMessages": snapshot,
                "responseText": text,
                "usage": usage,
                "requestId": request_id,
                "promptKey": prompt_key,
                "promptVersion": prompt_version,
            }
        )
        return text
    raise AssertionError("Unreachable retry state")
