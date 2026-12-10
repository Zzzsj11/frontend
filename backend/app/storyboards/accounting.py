from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.token_usage import add_llm_call_log, add_token_usage


def _persist_llm_calls(
    db: AsyncSession,
    calls: list[dict] | None,
    *,
    default_operation: str,
    user_id: str,
    project_id: str | None,
    project_task_id: str | None,
    storyboard_line_id: str | None = None,
    generation_job_id: str | None = None,
    operation_suffix: str = "",
) -> None:
    """把一次 LLM 编排的调用记录同时落 token 账本与 llm_call_logs 全量留痕（请求快照、返回原文、耗时）。"""
    for call in calls or []:
        operation = f"{call.get('operation') or default_operation}{operation_suffix}"
        provider = "all-in-one" if str(call.get("model") or settings.llm_model).endswith("-all-in-one") else (settings.llm_channel or "openai-compatible")
        add_token_usage(
            db,
            operation=operation,
            provider=provider,
            model=call.get("model") or settings.llm_model,
            usage=call.get("usage"),
            user_id=user_id,
            project_id=project_id,
            project_task_id=project_task_id,
            storyboard_line_id=storyboard_line_id,
            generation_job_id=generation_job_id,
            request_id=call.get("requestId"),
        )
        add_llm_call_log(
            db,
            operation=operation,
            provider=provider,
            model=call.get("model") or settings.llm_model,
            usage=call.get("usage"),
            user_id=user_id,
            project_id=project_id,
            project_task_id=project_task_id,
            storyboard_line_id=storyboard_line_id,
            generation_job_id=generation_job_id,
            request_id=call.get("requestId"),
            status=call.get("status") or "ok",
            error=call.get("error") or "",
            duration_ms=int(call.get("durationMs") or 0),
            request_messages=call.get("requestMessages"),
            response_text=call.get("responseText") or "",
            prompt_key=call.get("promptKey") or "",
            prompt_version=int(call.get("promptVersion") or 0),
        )
