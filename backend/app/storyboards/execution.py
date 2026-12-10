from __future__ import annotations

from typing import Any

from app.database import session_factory
from app.jobs import Job, JobExpiredError
from app.models import ProjectTaskModel
from app.storyboards.ass_execution import _run_ass_outline_generation
from app.storyboards.general_execution import _run_general_outline_generation
from app.storyboards.line_execution import _run_storyboard_line_generation
from app.storyboards.segment_execution import _run_segment_retry


async def run_storyboard_job(job: Job) -> dict[str, Any]:
    """Replay a persisted outline/segment job using only its durable request snapshot."""
    request = dict(job.request or {})
    task_id = str(job.project_task_id or request.get("task_id") or "")
    if not task_id or not job.user_id or not job.project_id:
        raise RuntimeError("分镜工单缺少用户、项目或任务标识")
    try:
        if job.kind == "ass_outline":
            return await _run_ass_outline_generation(
                task_id=task_id,
                user_id=job.user_id,
                project_id=job.project_id,
                segments=list(request.get("segments") or []),
                selected_humans=list(request.get("selected_humans") or []),
                role_ids=list(request.get("role_ids") or []),
                emotion=dict(request.get("emotion") or {}),
                extra_requirement=str(request.get("extra_requirement") or ""),
                job=job,
            )
        if job.kind == "general_outline":
            return await _run_general_outline_generation(
                task_id=task_id,
                user_id=job.user_id,
                project_id=job.project_id,
                selected_humans=list(request.get("selected_humans") or []),
                job=job,
            )
        if job.kind == "storyboard_line":
            return await _run_storyboard_line_generation(job)
        if job.kind == "ass_segment_retry":
            return await _run_segment_retry(
                task_id=task_id,
                scene_index=int(request["scene_index"]),
                segments=list(request.get("segments") or []),
                scene_plan=list(request.get("scene_plan") or []),
                story_bible=dict(request.get("story_bible") or {}),
                selected_humans=list(request.get("selected_humans") or []),
                extra_requirement=str(request.get("extra_requirement") or ""),
                emotion=dict(request.get("emotion") or {}),
                role_ids=list(request.get("role_ids") or []),
                user_id=job.user_id,
                project_id=job.project_id,
                job=job,
            )
        raise RuntimeError(f"不支持的分镜工单类型：{job.kind}")
    except Exception as exc:
        # Catch failures outside the provider call too (for example story-bible
        # assembly or database application) so the domain state never remains
        # indefinitely in outlining/segment_retry after a durable job fails.
        # A single prompt-line failure is represented by that line and must not
        # be mislabeled as a whole-outline failure.
        if job.kind == "storyboard_line" or isinstance(exc, JobExpiredError):
            raise
        async with session_factory() as session:
            task = await session.get(ProjectTaskModel, task_id)
            if task and task.deleted_at is None:
                config = dict(task.storyboard_config or {})
                current = dict(config.get("outlineProgress") or {})
                if job.kind == "ass_segment_retry":
                    current.update({"phase": "segment_retry_failed", "sceneIndex": request.get("scene_index"), "error": str(exc)[:300], "jobId": job.id})
                else:
                    current.update({"phase": "error", "error": f"分镜大纲生成失败：{exc}"[:300], "jobId": job.id})
                    task.status = "outline_failed"
                config["outlineProgress"] = current
                task.storyboard_config = config
                await session.commit()
        raise
