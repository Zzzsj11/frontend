from __future__ import annotations

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import session_factory
from app.jobs import Job, JobExpiredError, jobs
from app.media_constraints import normalize_video_duration
from app.models import AiModelModel, GenerationJobModel, ProjectTaskModel, StoryboardLineCastModel, StoryboardLineModel, utcnow
from app.project_access import uid
from app.story_bible import STORY_BIBLE_VERSION, build_general_story_bible, exact_durations
from app.storyboard_prompts.general_outline import generate_general_story_outline
from app.storyboards.accounting import _persist_llm_calls
from app.storyboards.characters import _general_character_composition


async def _apply_general_outline_to_lines(
    db: AsyncSession,
    lines: list[StoryboardLineModel],
    shots: list[dict],
    durations: list[float],
    *,
    config: dict,
    selected_humans: list[dict],
) -> None:
    """将通用分镜大纲结果回填到占位 lines（镜头类型、人物、时长与大纲字段）。"""
    now = utcnow()
    line_ids = [line.id for line in lines]
    await db.execute(
        update(StoryboardLineCastModel).where(StoryboardLineCastModel.storyboard_line_id.in_(line_ids), StoryboardLineCastModel.deleted_at.is_(None)).values(deleted_at=now)
    )
    for line, shot, duration in zip(lines, shots, durations, strict=True):
        character_composition = _general_character_composition(shot, config, selected_humans)
        line.shot_type = shot["shotType"]
        line.planned_duration = duration
        line.shot_options = {
            **(line.shot_options or {}),
            "duration": normalize_video_duration(duration, config.get("video_model")),
            "outlineScene": shot["outlineScene"],
            "outlineShot": shot["outlineShot"],
            "outlineIntent": shot["intent"],
            "characterAction": shot["characterAction"],
            "emotionalFocus": shot["emotionalFocus"],
            "cameraPurpose": shot["cameraPurpose"],
            "wardrobeGroupIndex": shot.get("wardrobeGroupIndex"),
            "wardrobeIntent": shot.get("wardrobeIntent") or "",
            "wardrobeByCharacter": shot.get("wardrobeByCharacter") or {},
            "outlineStatus": "ready",
        }
        if character_composition:
            line.shot_options["characterComposition"] = character_composition
        else:
            line.shot_options.pop("characterComposition", None)
        line.generation_status = "pending"
        line.generation_error = None
        line.prompt_context_hash = None
        for index, human_id in enumerate(shot["requiredCharacterIds"]):
            db.add(StoryboardLineCastModel(id=uid("linecast"), storyboard_line_id=line.id, digital_human_id=human_id, sort_order=index))


async def _run_general_outline_generation(
    *,
    task_id: str,
    user_id: str,
    project_id: str,
    selected_humans: list[dict],
    job: Job | None = None,
) -> dict[str, Any]:
    """后台执行通用分镜大纲生成；进度写 storyboard_config.outlineProgress 供 SSE 轮询推送。"""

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
            done = int(progress.get("shotsDone") or 0)
            total = max(1, int(progress.get("shotsTotal") or 1))
            await jobs.update_progress(job, 10 + min(75, int(done / total * 75)))

    async with session_factory() as session:
        task = await session.get(ProjectTaskModel, task_id)
        if not task or task.deleted_at is not None:
            return
        managed = bool(job and job.request.get("initialLinesPending"))
        if managed and job.request.get("initialOutlineApplied"):
            return {"taskId": task.id, "storyBibleVersion": STORY_BIBLE_VERSION}
        config = dict(task.storyboard_config or {})
        empty_count = int(config.get("empty_shot_count", 0))
        character_count = int(config.get("character_shot_count", 0))
        total = empty_count + character_count
        try:
            video_model = (
                await session.execute(
                    select(AiModelModel).where(
                        AiModelModel.code == config.get("video_model"),
                        AiModelModel.modality == "video",
                        AiModelModel.status == "active",
                        AiModelModel.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if video_model is None:
                raise ValueError("视频模型不可用，请重新选择模型")
            durations = exact_durations(config.get("total_duration", 0), total, video_model.capabilities or {})
            config["total_duration"] = sum(durations)
            await session.commit()  # Subsequent progress writes use short transactions.
            outline = await generate_general_story_outline(config=config, selected_humans=selected_humans, on_progress=on_progress)
        except Exception as exc:
            _persist_llm_calls(
                session,
                getattr(exc, "usage_records", None),
                default_operation="general_story_outline",
                user_id=user_id,
                project_id=project_id,
                project_task_id=task_id,
                generation_job_id=job.id if job else None,
                operation_suffix="_failed",
            )
            await session.refresh(task, with_for_update=True)
            failed_config = dict(task.storyboard_config or {})
            failed_config["outlineProgress"] = {"phase": "error", "shotsDone": 0, "shotsTotal": total, "error": f"通用分镜大纲生成失败：{exc}"[:300]}
            task.storyboard_config = failed_config
            task.status = "outline_failed"
            await session.commit()
            if getattr(exc, "usage_records", None):
                exc.usage_recorded = True
            raise
        for shot in outline["shots"]:
            composition = _general_character_composition(shot, config, selected_humans)
            if composition:
                shot["characterComposition"] = composition
        story_bible = await build_general_story_bible(config=config, shots=outline["shots"], durations=durations)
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
        if managed:
            stored = await session.get(GenerationJobModel, job.id, with_for_update=True)
            if not stored or stored.deleted_at or stored.worker_id != job.worker_id:
                raise JobExpiredError("定制分镜大纲已删除或被其他 Worker 接管")
            stored.request = {**stored.request, "initialOutlineApplied": True}
        done_config = dict(task.storyboard_config or {})
        done_config["total_duration"] = sum(durations)
        done_config["storyBible"] = story_bible
        done_config["outlineProtocolVersion"] = outline.get("protocolVersion", "v1")
        done_config.pop("outlineProgress", None)
        task.storyboard_config = done_config
        task.status = "generating"
        await _apply_general_outline_to_lines(
            session,
            lines,
            outline["shots"],
            durations,
            config=config,
            selected_humans=selected_humans,
        )
        _persist_llm_calls(
            session,
            outline["usageRecords"],
            default_operation="general_story_outline",
            user_id=user_id,
            project_id=project_id,
            project_task_id=task_id,
            generation_job_id=job.id if job else None,
        )
        await session.commit()
        return {"taskId": task_id, "storyBibleVersion": story_bible.get("version") or STORY_BIBLE_VERSION}
