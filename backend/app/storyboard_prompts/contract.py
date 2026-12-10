from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

PROMPT_VERSION = "storyboard-v7"


SCHEMA_VERSION = "storyboard-line-v2"


STRUCTURAL_TYPES = {"intro", "interlude", "outro"}


GENERAL_WARDROBE_GROUP_SIZE = 3


# 大纲生成进度回调：V1 使用 planning/segments，V2 使用 planning/shots 两阶段。
ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]


LlmCallOverride = Callable[..., Awaitable[str]]


class StoryboardPromptError(ValueError):
    def __init__(self, message: str, *, usage_records: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.usage_records = usage_records or []
        self.usage = _sum_usage(self.usage_records)
        self.request_id = self.usage_records[-1].get("requestId") if self.usage_records else None


def _usage_dict(response: Any) -> dict[str, Any]:
    return response.usage.model_dump(mode="json") if response.usage else {}


def _sum_usage(records: list[dict[str, Any]]) -> dict[str, int]:
    def value(usage: dict[str, Any], *keys: str) -> int:
        return next((int(usage[key] or 0) for key in keys if key in usage), 0)

    return {
        "input_tokens": sum(value(item.get("usage") or {}, "input_tokens", "prompt_tokens") for item in records),
        "output_tokens": sum(value(item.get("usage") or {}, "output_tokens", "completion_tokens") for item in records),
    }


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    # 1) 尝试从 ``` 围栏中提取
    fence_match = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", cleaned, re.DOTALL | re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    # 2) 找到第一个 { 或 [，从那里开始解析
    start = next((i for i, ch in enumerate(cleaned) if ch in "{["), 0)
    if start > 0:
        cleaned = cleaned[start:]
    decoder = json.JSONDecoder()
    last_error = None
    while cleaned:
        try:
            value, end = decoder.raw_decode(cleaned)
        except json.JSONDecodeError as exc:
            last_error = exc
            # 跳过当前字符重试（处理 LLM 在 JSON 前插了非 JSON 文本的情况）
            cleaned = cleaned[1:]
            continue
        # JSON 解析成功即可接受，忽略后面的额外文字
        if not isinstance(value, dict):
            raise ValueError("模型返回值不是 JSON 对象")
        return value
    if last_error:
        raise ValueError("模型没有返回可解析的 JSON 对象") from last_error
    raise ValueError("模型没有返回可解析的 JSON 对象")
