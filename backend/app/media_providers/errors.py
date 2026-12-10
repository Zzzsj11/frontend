from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.error_logging import _redact


class ProviderError(RuntimeError):
    pass


class ProviderRejectedError(ProviderError):
    """The provider returned a definite rejection before creating a task."""

    submission_certain = True


class ProviderSubmissionUncertainError(ProviderError):
    """Both idempotent creation attempts ended before a definitive response arrived."""

    submission_certain = False


# AIGC 供应商错误码 → 用户友好提示
_AIGC_FRIENDLY_ERRORS: dict[str, str] = {
    "VID-4030": "视频生成额度已用尽，请联系管理员充值或更换 API Key",
    "IMG-4030": "图片生成额度已用尽，请联系管理员充值或更换 API Key",
}


# AIGC 供应商英文错误关键词 → 中文友好提示（按顺序匹配，首个命中的生效）
_PROVIDER_ERROR_TRANSLATIONS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"may contain real person", re.IGNORECASE),
        "输入参考图疑似包含真实人物，受平台合规限制无法生成。请更换为系统角色或 AI 生成的人物素材",
    ),
    (
        re.compile(r"content polic|sensitive (?:content|information)|unsafe content|violat", re.IGNORECASE),
        "内容未通过平台安全合规校验，请调整画面内容或提示词后重试",
    ),
    (
        re.compile(r"invalid (api.?key|token)|unauthorized|permission denied|api key not (found|valid)", re.IGNORECASE),
        "接口密钥无效或未授权，请联系管理员检查 API Key 配置",
    ),
]


_REQUEST_ID_RE = re.compile(r"request\s*id[:\s]*([a-zA-Z0-9\-]+)", re.IGNORECASE)


_PROVIDER_ERROR_BODY_MAX_CHARS = 4000


def _provider_error_body(body: Any) -> str:
    """保留供应商原始错误正文，同时避免密钥等敏感字段进入工单错误。"""
    try:
        text = json.dumps(_redact(body), ensure_ascii=False, separators=(",", ":"))
    except Exception:
        text = str(body)
    if len(text) > _PROVIDER_ERROR_BODY_MAX_CHARS:
        return f"{text[:_PROVIDER_ERROR_BODY_MAX_CHARS]}…（响应正文已截断）"
    return text


def _provider_error_message(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    for value in (body.get("msg"), body.get("message"), body.get("detail")):
        if isinstance(value, str) and value.strip():
            return value.strip()
    error = body.get("error")
    if isinstance(error, str):
        return error.strip()
    if isinstance(error, dict):
        for value in (error.get("message"), error.get("msg"), error.get("detail"), error.get("code")):
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


class ProviderModerationError(ProviderError):
    """Keep supplier moderation stage independent from translated display text."""

    def __init__(self, message: str, code: str, stage: str) -> None:
        super().__init__(message)
        self.code = code
        self.stage = stage


def _task_failure(data: dict[str, Any], status: str) -> ProviderError:
    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    code = str(error.get("code") or "")
    reason = str(data.get("failReason") or error.get("message") or f"生成任务状态：{status}")
    stage = ""
    if code.startswith("Input") and "SensitiveContentDetected" in code:
        stage = "input"
    elif code.startswith("Output") and "SensitiveContentDetected" in code:
        stage = "output"
    elif not code and re.search(r"input (?:text|image|video|audio).*sensitive", reason, re.I):
        stage = "input"
    elif not code and re.search(r"output video.*sensitive", reason, re.I):
        stage = "output"
    message = translate_provider_error(reason)
    if stage:
        label = "输入提示词或素材" if stage == "input" else "生成结果"
        if code == "InputTextSensitiveContentDetected":
            label = "输入提示词"
        message = f"{label}未通过平台安全合规校验，请检查内容后再提交"
        match = _REQUEST_ID_RE.search(reason)
        if match:
            message += f"（请求ID：{match.group(1)}）"
    if code:
        message += f"（供应商错误码：{code}）"
    return ProviderModerationError(message, code, stage) if stage else ProviderError(message)


def translate_provider_error(msg: str) -> str:
    """把上游返回的英文错误翻译为中文友好提示；request id 单独保留，便于排查问题。"""
    if not msg:
        return msg
    request_id = ""
    match = _REQUEST_ID_RE.search(msg)
    if match:
        request_id = match.group(1)
    clean = _REQUEST_ID_RE.sub("", msg)
    translated = msg
    for pattern, friendly in _PROVIDER_ERROR_TRANSLATIONS:
        if pattern.search(clean):
            translated = friendly
            break
    if request_id:
        translated = f"{translated}（请求ID：{request_id}）"
    return translated


def _raise_for_status(response: httpx.Response) -> None:
    """对 AIGC 返回的 HTTP 错误，尝试解析 body 中的业务错误码并翻译为友好提示。"""
    try:
        response.raise_for_status()
        return
    except httpx.HTTPStatusError as exc:
        error_type = ProviderSubmissionUncertainError if response.status_code >= 500 or response.status_code == 408 else ProviderRejectedError
        try:
            body = response.json()
            data = body.get("data") if isinstance(body, dict) else None
            code = (data or {}).get("code", "") if isinstance(data, dict) else ""
            msg = _provider_error_message(body)
        except Exception:
            raw_body = str(_redact(response.text.strip()))
            suffix = f"；供应商响应：{raw_body[:_PROVIDER_ERROR_BODY_MAX_CHARS]}" if raw_body else ""
            raise error_type(f"{exc}{suffix}") from exc
        body_text = _provider_error_body(body)
        body_suffix = f"；供应商响应：{body_text}"
        friendly = _AIGC_FRIENDLY_ERRORS.get(code)
        if friendly:
            raise error_type(f"{friendly}{body_suffix}") from exc
        if msg:
            raise error_type(f"{translate_provider_error(msg)}{body_suffix}") from exc
        raise error_type(f"{exc}{body_suffix}") from exc
