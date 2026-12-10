from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_attribution import require_generation_attribution
from app.auth import CurrentUser, stream_session_active
from app.database import database_session, session_factory
from app.generation_constraints import OUTLINE_STALE_SECONDS
from app.jobs import jobs
from app.models import AiModelModel, GenerationJobModel, ProjectCastModel, ProjectTaskModel, StoryboardLineModel, UserModel, utcnow
from app.project_access import owned_task, owned_task_query, visible_humans
from app.story_bible import exact_durations
from app.storyboards.characters import _identity_only_human
from app.storyboards.execution import run_storyboard_job
from app.usage_quota import consume_daily_quota

router = APIRouter(prefix="/api")


@router.post("/tasks/{task_id}/storyboard-outline/regenerate", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def regenerate_storyboard_outline(task_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    await db.scalar(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    task = await owned_task(db, user.id, task_id)
    task = (await db.execute(select(ProjectTaskModel).where(ProjectTaskModel.id == task.id).with_for_update().execution_options(populate_existing=True))).scalar_one()
    if task.storyboard_type not in ("ass", "general"):
        raise HTTPException(422, "该分镜类型不支持生成全局大纲")
    current_progress = (task.storyboard_config or {}).get("outlineProgress") or {}
    if current_progress.get("phase") == "segment_retry":
        raise HTTPException(409, "场景段正在重新生成中，请等待本轮完成后再生成全局大纲")
    if task.status == "outlining":
        # 进度回调会持续刷新 updated_at；超过阈值未刷新视为后台任务丢失（服务重启等）的僵尸状态，放行重新生成
        # sqlite 读回的 updated_at 不带时区，与 aware 的 utcnow 相减前需要补齐
        updated_at = task.updated_at
        if updated_at and updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=utcnow().tzinfo)
        stale_seconds = (utcnow() - updated_at).total_seconds() if updated_at else 999999
        if stale_seconds < OUTLINE_STALE_SECONDS or await db.scalar(
            select(GenerationJobModel.id)
            .where(
                GenerationJobModel.project_task_id == task_id,
                GenerationJobModel.kind.in_(("ass_outline", "general_outline")),
                GenerationJobModel.status.in_(("queued", "running")),
                GenerationJobModel.deleted_at.is_(None),
            )
            .limit(1)
        ):
            raise HTTPException(409, "分镜大纲正在生成中，请等待本轮完成后再提交")
    if (task.storyboard_config or {}).get("serverManaged") and task.status == "generating":
        raise HTTPException(409, "后台正在生成本组初次提示词，请等待当前批次完成")
    cast_links = list(
        (await db.execute(select(ProjectCastModel).where(ProjectCastModel.project_task_id == task.id, ProjectCastModel.deleted_at.is_(None)).order_by(ProjectCastModel.sort_order)))
        .scalars()
        .all()
    )
    role_ids = [item.digital_human_id for item in cast_links]
    humans = await visible_humans(db, user.id, role_ids)
    human_by_id = {item.id: item for item in humans}
    selected_humans = [_identity_only_human(item) for human_id in role_ids if (item := human_by_id.get(human_id))]
    config_for_cast = dict(task.storyboard_config or {})
    if not selected_humans and (task.storyboard_type != "general" or int(config_for_cast.get("character_shot_count", 0)) > 0):
        raise HTTPException(422, "该任务还未选择人物，请先在人物栏选择人物后再生成分镜大纲")
    if task.storyboard_type == "general":
        video_model = (
            await db.execute(
                select(AiModelModel).where(
                    AiModelModel.code == config_for_cast.get("video_model"),
                    AiModelModel.modality == "video",
                    AiModelModel.status == "active",
                    AiModelModel.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if video_model is None:
            raise HTTPException(422, "视频模型不可用，请重新选择模型")
        count = int(config_for_cast.get("empty_shot_count", 0)) + int(config_for_cast.get("character_shot_count", 0))
        try:
            durations = exact_durations(config_for_cast.get("total_duration", 0), count, video_model.capabilities or {})
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        task.storyboard_config = {**config_for_cast, "total_duration": sum(durations)}
    await consume_daily_quota(db, user_id=user.id, category="chat", commit=False)

    if task.storyboard_type == "general":
        config = dict(task.storyboard_config or {})
        config.pop("serverManaged", None)
        shots_total = int(config.get("empty_shot_count", 0)) + int(config.get("character_shot_count", 0))
        progress = {"phase": "generating", "shotsDone": 0, "shotsTotal": shots_total, "startedAt": utcnow().isoformat()}
        job = await jobs.enqueue(
            db,
            "general_outline",
            {"selected_humans": selected_humans, "_provider": "internal"},
            user_id=user.id,
            project_id=task.project_id,
            project_task_id=task.id,
        )
        progress["jobId"] = job.id
        config["outlineProgress"] = progress
        task.storyboard_config = config
        task.status = "outlining"
        await db.commit()
        await jobs.dispatch(job, run_storyboard_job)
        return {"taskId": task.id, "jobId": job.id, "status": "outlining", "progress": progress}

    lines = list(
        (
            await db.execute(
                select(StoryboardLineModel)
                .where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None))
                .order_by(StoryboardLineModel.sort_order, StoryboardLineModel.id)
            )
        )
        .scalars()
        .all()
    )
    segments = [
        {
            "index": line.sort_order,
            "start": line.start_time,
            "end": line.end_time,
            "lyrics": line.lyrics,
            "segmentType": (line.shot_options or {}).get("segmentType", "lyric"),
            "timelineLabel": (line.shot_options or {}).get("timelineLabel") or line.lyrics,
        }
        for line in lines
    ]
    progress = {"phase": "planning", "segmentsDone": 0, "segmentsTotal": 0, "startedAt": utcnow().isoformat()}
    config = dict(task.storyboard_config or {})
    job = await jobs.enqueue(
        db,
        "ass_outline",
        {
            "segments": segments,
            "selected_humans": selected_humans,
            "role_ids": role_ids,
            "emotion": (task.storyboard_config or {}).get("songEmotion") or {},
            "extra_requirement": task.extra_requirement or "",
            "_provider": "internal",
        },
        user_id=user.id,
        project_id=task.project_id,
        project_task_id=task.id,
    )
    progress["jobId"] = job.id
    config["outlineProgress"] = progress
    task.storyboard_config = config
    task.status = "outlining"
    await db.commit()
    await jobs.dispatch(job, run_storyboard_job)
    return {"taskId": task.id, "jobId": job.id, "status": "outlining", "progress": progress}


@router.get("/tasks/{task_id}/storyboard-outline/events")
async def storyboard_outline_events(task_id: str, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> StreamingResponse:
    """大纲生成进度的 SSE 推送：轮询任务行的 status 与 outlineProgress，终态后关闭。"""
    task = ProjectTaskModel
    scoped = owned_task_query(user.id, task_id)
    if not await db.scalar(scoped.with_only_columns(task.id)):
        raise HTTPException(404, "子项目不存在")
    progress_query = scoped.with_only_columns(task.status, task.storyboard_config["outlineProgress"].label("progress"))
    await db.close()

    async def stream():
        last = None
        while not await request.is_disconnected() and await stream_session_active(request, user.id):
            async with session_factory() as session:
                current = (await session.execute(progress_query)).one_or_none()
            if not current:
                return
            progress = current.progress or {}
            has_outline = current.status == "outlining"
            has_segment_retry = progress.get("phase") == "segment_retry"
            marker = (current.status, json.dumps(progress, sort_keys=True, ensure_ascii=False))
            if marker != last:
                payload = {"type": "outline", "taskId": task_id, "status": current.status, "progress": progress}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                last = marker
            if not has_outline and not has_segment_retry:
                return
            await asyncio.sleep(0.75)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/tasks/{task_id}/storyboard-outline/segments/{scene_index}/regenerate", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def regenerate_storyboard_outline_segment(task_id: str, scene_index: int, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    await db.scalar(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    task = await owned_task(db, user.id, task_id)
    task = (await db.execute(select(ProjectTaskModel).where(ProjectTaskModel.id == task.id).with_for_update().execution_options(populate_existing=True))).scalar_one()
    if task.storyboard_type != "ass":
        raise HTTPException(422, "只有 ASS 分镜支持场景段重试")
    if task.status == "outlining":
        raise HTTPException(409, "全局大纲正在生成中，请等待本轮完成后再重试场景段")
    story_bible = dict((task.storyboard_config or {}).get("storyBible") or {})
    scene_plan = story_bible.get("scenePlan") or []
    if not 0 <= scene_index < len(scene_plan):
        raise HTTPException(422, "场景段序号超出范围")
    lines = list(
        (
            await db.execute(
                select(StoryboardLineModel)
                .where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None))
                .order_by(StoryboardLineModel.sort_order, StoryboardLineModel.id)
            )
        )
        .scalars()
        .all()
    )
    cast_links = list(
        (await db.execute(select(ProjectCastModel).where(ProjectCastModel.project_task_id == task.id, ProjectCastModel.deleted_at.is_(None)).order_by(ProjectCastModel.sort_order)))
        .scalars()
        .all()
    )
    role_ids = [item.digital_human_id for item in cast_links]
    humans = await visible_humans(db, user.id, role_ids)
    human_by_id = {item.id: item for item in humans}
    selected_humans = [_identity_only_human(item) for human_id in role_ids if (item := human_by_id.get(human_id))]
    if not selected_humans:
        raise HTTPException(422, "该任务还未选择人物，请先在人物栏选择人物后再重试场景段")
    segments = [
        {
            "index": line.sort_order,
            "start": line.start_time,
            "end": line.end_time,
            "lyrics": line.lyrics,
            "segmentType": (line.shot_options or {}).get("segmentType", "lyric"),
            "timelineLabel": (line.shot_options or {}).get("timelineLabel") or line.lyrics,
        }
        for line in lines
    ]
    old_shots = list(story_bible.get("shots") or [])
    if len(old_shots) != len(segments):
        raise HTTPException(422, "分镜数据与时间轴不一致，请重新生成全局大纲")
    # 幂等：该场景段正在后台重试中
    current_progress = (task.storyboard_config or {}).get("outlineProgress") or {}
    if current_progress.get("phase") == "segment_retry":
        raise HTTPException(409, "已有场景段正在重新生成中，请等待本轮完成后再提交")
    await consume_daily_quota(db, user_id=user.id, category="chat", commit=False)
    emotion = (task.storyboard_config or {}).get("songEmotion") or {}
    progress = {"phase": "segment_retry", "sceneIndex": scene_index, "startedAt": utcnow().isoformat()}
    config = dict(task.storyboard_config or {})
    job = await jobs.enqueue(
        db,
        "ass_segment_retry",
        {
            "scene_index": scene_index,
            "segments": segments,
            "scene_plan": scene_plan,
            "story_bible": story_bible,
            "selected_humans": selected_humans,
            "extra_requirement": task.extra_requirement or "",
            "emotion": emotion,
            "role_ids": role_ids,
            "_provider": "internal",
        },
        user_id=user.id,
        project_id=task.project_id,
        project_task_id=task.id,
    )
    progress["jobId"] = job.id
    config["outlineProgress"] = progress
    task.storyboard_config = config
    await db.commit()
    await jobs.dispatch(job, run_storyboard_job)
    return {"taskId": task.id, "jobId": job.id, "sceneIndex": scene_index, "status": "segment_retrying", "progress": progress}
