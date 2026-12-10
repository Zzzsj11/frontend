from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select

from app.config import settings
from app.database import session_factory
from app.error_logging import redact_error_text
from app.jobs import Job
from app.models import ProjectTaskModel, StoryboardLineCastModel, StoryboardLineModel, utcnow
from app.project_access import uid
from app.storyboard_prompts.line import generate_storyboard_line
from app.storyboards.accounting import _persist_llm_calls
from app.storyboards.status import _refresh_storyboard_status_for_task, storyboard_generation_slots

logger = logging.getLogger(__name__)


async def _persist_storyboard_line_failure(job: Job, line_id: str, task_id: str, exc: Exception) -> None:
    async with session_factory() as session:
        line = await session.get(StoryboardLineModel, line_id)
        task = await session.get(ProjectTaskModel, task_id)
        if not line or line.deleted_at is not None or not task or task.deleted_at is not None:
            raise exc
        line.generation_status, line.generation_error = "failed", redact_error_text(str(exc))
        failed_calls = getattr(exc, "usage_records", None) or [{"operation": "storyboard_line", "usage": getattr(exc, "usage", {}), "requestId": getattr(exc, "request_id", None)}]
        _persist_llm_calls(
            session,
            failed_calls,
            default_operation="storyboard_line",
            user_id=job.user_id,
            project_id=job.project_id,
            project_task_id=task.id,
            storyboard_line_id=line.id,
            generation_job_id=job.id,
            operation_suffix="_failed",
        )
        await session.commit()
    try:
        await _refresh_storyboard_status_for_task(task_id)
    except Exception:
        logger.exception("storyboard status refresh failed after line failure", extra={"task_id": task_id, "line_id": line_id})


async def _run_storyboard_line_generation(job: Job) -> dict[str, Any]:
    """Replay one storyboard prompt job exclusively from its durable request snapshot."""
    request = dict(job.request or {})
    line_id = str(job.storyboard_line_id or "")
    task_id = str(job.project_task_id or "")
    if not line_id or not task_id or not job.user_id:
        raise RuntimeError("逐镜分镜工单缺少用户、任务或分镜标识")
    # 模型调用期间不持有数据库连接；高并发提示词只占网络协程，DB仅用于前后两个短事务。
    async with session_factory() as read_session:
        line = await read_session.get(StoryboardLineModel, line_id)
        task = await read_session.get(ProjectTaskModel, task_id)
        if not line or line.deleted_at is not None or not task or task.deleted_at is not None:
            raise RuntimeError("逐镜分镜工单关联的数据不存在")
        storyboard_type = task.storyboard_type
    try:
        async with storyboard_generation_slots:
            try:
                from ..text_admission import text_slot

                # 排队不占供应商执行超时预算；内部调用复用此槽位，修复轮不再排队。
                async with text_slot():
                    result = await asyncio.wait_for(
                        generate_storyboard_line(
                            source=str(request.get("source") or storyboard_type),
                            current=dict(request.get("current") or {}),
                            full_context=dict(request.get("full_context") or {}),
                            allowed_humans=list(request.get("allowed_humans") or []),
                        ),
                        timeout=settings.storyboard_line_timeout_seconds,
                    )
            except TimeoutError as exc:
                raise TimeoutError(f"逐镜提示词生成超过{max(1, settings.storyboard_line_timeout_seconds // 60)}分钟，已判定失败，请重新生成") from exc
        async with session_factory() as session:
            line = await session.get(StoryboardLineModel, line_id)
            task = await session.get(ProjectTaskModel, task_id)
            if not line or line.deleted_at is not None or not task or task.deleted_at is not None:
                raise RuntimeError("逐镜分镜工单完成时关联数据已被删除")
            line.scene_prompt, line.shot_prompt = result["scenePrompt"], result["shotPrompt"]
            line.generation_status = "succeeded"
            line.prompt_context_hash = str(request.get("context_hash") or "") or None
            line.generated_at = utcnow()
            if task.storyboard_type == "ass":
                links = list(
                    (
                        await session.execute(
                            select(StoryboardLineCastModel).where(
                                StoryboardLineCastModel.storyboard_line_id == line.id,
                                StoryboardLineCastModel.deleted_at.is_(None),
                            )
                        )
                    ).scalars()
                )
                for item in links:
                    item.deleted_at = utcnow()
                for index, human_id in enumerate(result["digitalHumanIds"]):
                    session.add(StoryboardLineCastModel(id=uid("linecast"), storyboard_line_id=line.id, digital_human_id=human_id, sort_order=index))
            usage_records = result.get("usageRecords") or [{"operation": "storyboard_line", "usage": result.get("usage"), "requestId": result.get("requestId")}]
            _persist_llm_calls(
                session,
                usage_records,
                default_operation="storyboard_line",
                user_id=job.user_id,
                project_id=job.project_id,
                project_task_id=task.id,
                storyboard_line_id=line.id,
                generation_job_id=job.id,
            )
            await session.commit()
    except Exception as exc:
        await _persist_storyboard_line_failure(job, line_id, task_id, exc)
        exc.usage_recorded = True
        raise
    try:
        await _refresh_storyboard_status_for_task(task_id)
    except Exception:
        # The generated prompts and their usage are already durable. Do not turn a
        # successful model call into a failed job solely because summary refresh failed.
        logger.exception("storyboard status refresh failed after line success", extra={"task_id": task_id, "line_id": line_id})
    slim_records = [{key: value for key, value in call.items() if key not in ("requestMessages", "responseText")} for call in result.get("usageRecords") or []]
    return {**result, "usageRecords": slim_records}
