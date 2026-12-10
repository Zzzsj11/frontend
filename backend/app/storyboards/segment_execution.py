from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.database import session_factory
from app.jobs import Job, jobs
from app.models import ProjectTaskModel, StoryboardLineModel, utcnow
from app.story_bible import build_ass_story_bible
from app.storyboard_prompts.ass_outline import regenerate_ass_scene_segment
from app.storyboard_prompts.ass_structure import finalize_shot_durations
from app.storyboards.accounting import _persist_llm_calls
from app.storyboards.ass_execution import _apply_story_bible_to_lines


async def _run_segment_retry(
    *,
    task_id: str,
    scene_index: int,
    segments: list[dict],
    scene_plan: list[dict],
    story_bible: dict[str, Any],
    selected_humans: list[dict],
    extra_requirement: str,
    emotion: dict,
    role_ids: list[str],
    user_id: str,
    project_id: str,
    job: Job | None = None,
) -> dict[str, Any]:
    """后台执行单个场景段的重新生成，完成后更新 storyBible 与分镜行。"""
    old_shots = list(story_bible.get("shots") or [])
    try:
        result = await regenerate_ass_scene_segment(
            segments=segments,
            scene_plan=scene_plan,
            scene_index=scene_index,
            global_visual=story_bible.get("globalVisual") or {},
            emotion=emotion,
            selected_humans=selected_humans,
            extra_requirement=extra_requirement,
        )
    except Exception as exc:
        async with session_factory() as session:
            task = await session.get(ProjectTaskModel, task_id)
            if not task or task.deleted_at is not None:
                return
            _persist_llm_calls(
                session,
                getattr(exc, "usage_records", None),
                default_operation="ass_scene_segment",
                user_id=user_id,
                project_id=project_id,
                project_task_id=task_id,
                generation_job_id=job.id if job else None,
            )
            config = dict(task.storyboard_config or {})
            config["outlineProgress"] = {"phase": "segment_retry_failed", "sceneIndex": scene_index, "error": str(exc)[:300]}
            task.storyboard_config = config
            await session.commit()
        if getattr(exc, "usage_records", None):
            exc.usage_recorded = True
        raise
    async with session_factory() as session:
        task = await session.get(ProjectTaskModel, task_id)
        if not task or task.deleted_at is not None:
            return
        lines = list(
            (
                await session.execute(
                    select(StoryboardLineModel)
                    .where(StoryboardLineModel.project_task_id == task_id, StoryboardLineModel.deleted_at.is_(None))
                    .order_by(StoryboardLineModel.sort_order, StoryboardLineModel.id)
                )
            )
            .scalars()
            .all()
        )
        shot_start, shot_count = result["shotStart"], result["shotCount"]
        updated_shots = old_shots[:shot_start] + result["shots"] + old_shots[shot_start + shot_count :]
        for position, shot in enumerate(updated_shots):
            shot["index"] = position
        finalize_shot_durations(updated_shots, segments)
        prefix = f"s{scene_index + 1}."
        merged_outline = {
            "globalVisual": story_bible.get("globalVisual"),
            "locations": story_bible.get("locations") or [],
            "motifs": [m for m in (story_bible.get("motifs") or []) if not str(m.get("id") or "").startswith(prefix)] + result["motifs"],
            "scenePlan": scene_plan,
            "failedSegments": [item for item in (story_bible.get("failedSegments") or []) if item.get("sceneIndex") != scene_index],
            "shots": updated_shots,
        }
        new_bible = await build_ass_story_bible(
            segments=segments,
            emotion=emotion,
            role_ids=role_ids,
            extra_requirement=extra_requirement or "",
            outline=merged_outline,
        )
        config = dict(task.storyboard_config or {})
        config["storyBible"] = new_bible
        config.pop("outlineProgress", None)
        task.storyboard_config = config
        target_lines = lines[shot_start : shot_start + shot_count]
        segment_plans = new_bible["shots"][shot_start : shot_start + shot_count]
        await _apply_story_bible_to_lines(session, target_lines, segment_plans, now=utcnow())
        _persist_llm_calls(
            session,
            result["usageRecords"],
            default_operation="ass_scene_segment",
            user_id=user_id,
            project_id=project_id,
            project_task_id=task_id,
            generation_job_id=job.id if job else None,
        )
        await session.commit()
        if job:
            await jobs.update_progress(job, 95)
        return {"taskId": task_id, "sceneIndex": scene_index, "shotStart": shot_start, "shotCount": shot_count}
