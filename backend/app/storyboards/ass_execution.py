from __future__ import annotations

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import session_factory
from app.jobs import Job, jobs
from app.media_constraints import normalize_video_duration
from app.models import ProjectTaskModel, StoryboardLineCastModel, StoryboardLineModel, utcnow
from app.project_access import uid
from app.story_bible import STORY_BIBLE_VERSION, build_ass_story_bible
from app.storyboard_prompts.ass_outline import generate_ass_story_outline
from app.storyboards.accounting import _persist_llm_calls


async def _apply_story_bible_to_lines(db: AsyncSession, lines: list[StoryboardLineModel], plans: list[dict], *, now) -> None:
    line_ids = [line.id for line in lines]
    await db.execute(
        update(StoryboardLineCastModel).where(StoryboardLineCastModel.storyboard_line_id.in_(line_ids), StoryboardLineCastModel.deleted_at.is_(None)).values(deleted_at=now)
    )
    for line, plan in zip(lines, plans, strict=True):
        line.shot_type = plan["shotType"]
        line.planned_duration = float(normalize_video_duration(plan["materialDuration"], (line.shot_options or {}).get("videoModel")))
        line.shot_options = {
            **(line.shot_options or {}),
            "duration": normalize_video_duration(line.planned_duration, (line.shot_options or {}).get("videoModel")),
            "sourceDuration": plan["sourceDuration"],
            "gapBefore": plan["gapBefore"],
            "gapAfter": plan["gapAfter"],
            "gapAfterAllocation": plan["gapAfterAllocation"],
            "materialDuration": plan["materialDuration"],
            "outlineIntent": plan["intent"],
            "locationId": plan["locationId"],
            "locationChange": plan["locationChange"],
            "characterAction": plan["characterAction"],
            "emotionalFocus": plan["emotionalFocus"],
            "cameraPurpose": plan["cameraPurpose"],
            "motifIds": plan["motifIds"],
            "outlineStatus": plan.get("outlineStatus", "ready"),
            "sceneIndex": plan.get("sceneIndex"),
            "wardrobeByCharacter": plan.get("wardrobeByCharacter") or {},
        }
        line.scene_prompt = ""
        line.shot_prompt = ""
        line.generation_status = "pending"
        line.generation_error = None
        line.prompt_context_hash = None
        for index, human_id in enumerate(plan["requiredCharacterIds"]):
            db.add(StoryboardLineCastModel(id=uid("linecast"), storyboard_line_id=line.id, digital_human_id=human_id, sort_order=index))


async def _run_ass_outline_generation(
    *,
    task_id: str,
    user_id: str,
    project_id: str,
    segments: list[dict],
    selected_humans: list[dict],
    role_ids: list[str],
    emotion: dict,
    extra_requirement: str,
    job: Job | None = None,
) -> dict[str, Any]:
    """后台执行 ASS 两轮大纲生成；进度写 storyboard_config.outlineProgress 供 SSE 轮询推送。"""

    async def on_progress(progress: dict) -> None:
        async with session_factory() as progress_session:
            item = await progress_session.get(ProjectTaskModel, task_id, with_for_update=True)
            if not item or item.deleted_at is not None:
                return
            config = dict(item.storyboard_config or {})
            active_id = (config.get("outlineProgress") or {}).get("jobId")
            if job and active_id and active_id != job.id:
                return
            config["outlineProgress"] = {**progress, **({"jobId": job.id} if job else {})}
            item.storyboard_config = config
            await progress_session.commit()
        if job:
            done = int(progress.get("stagesDone") or progress.get("segmentsDone") or 0)
            total = max(1, int(progress.get("stagesTotal") or progress.get("segmentsTotal") or 1))
            await jobs.update_progress(job, 10 + min(75, int(done / total * 75)))

    async with session_factory() as session:
        task = await session.get(ProjectTaskModel, task_id)
        if not task or task.deleted_at is not None:
            return
        await session.commit()  # Release the checkout during model I/O.
        try:
            outline = await generate_ass_story_outline(
                segments=segments,
                emotion=emotion,
                selected_humans=selected_humans,
                extra_requirement=extra_requirement,
                on_progress=on_progress,
            )
        except Exception as exc:
            _persist_llm_calls(
                session,
                getattr(exc, "usage_records", None),
                default_operation="ass_scene_plan",
                user_id=user_id,
                project_id=project_id,
                project_task_id=task_id,
                generation_job_id=job.id if job else None,
                operation_suffix="_failed",
            )
            await session.refresh(task, with_for_update=True)
            config = dict(task.storyboard_config or {})
            config["outlineProgress"] = {"phase": "error", "segmentsDone": 0, "segmentsTotal": 0, "error": f"ASS 分镜大纲生成失败：{exc}"[:300]}
            task.storyboard_config = config
            task.status = "outline_failed"
            await session.commit()
            if getattr(exc, "usage_records", None):
                exc.usage_recorded = True
            raise
        story_bible = await build_ass_story_bible(
            segments=segments,
            emotion=emotion,
            role_ids=role_ids,
            extra_requirement=extra_requirement,
            outline=outline,
        )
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
        await session.refresh(task, with_for_update=True)
        config = dict(task.storyboard_config or {})
        config["storyBible"] = story_bible
        config["outlineProtocolVersion"] = outline.get("protocolVersion", "v1")
        config.pop("outlineProgress", None)
        task.storyboard_config = config
        task.status = "generating"
        await _apply_story_bible_to_lines(session, lines, story_bible["shots"], now=utcnow())
        _persist_llm_calls(
            session,
            outline["usageRecords"],
            default_operation="ass_story_outline",
            user_id=user_id,
            project_id=project_id,
            project_task_id=task_id,
            generation_job_id=job.id if job else None,
        )
        await session.commit()
        return {"taskId": task_id, "storyBibleVersion": story_bible.get("version") or STORY_BIBLE_VERSION}
