from __future__ import annotations

from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.database import database_session
from app.image_model_policy import validate_image_selection
from app.media_constraints import normalize_video_duration
from app.model_access import require_active_model
from app.models import AiModelModel, ProjectCastModel, ProjectTaskModel, StoryboardLineModel, utcnow
from app.project_access import owned_project, uid, visible_humans
from app.schemas import GeneralStoryboardCreate, RandomGeneralStoryboardCreate
from app.story_bible import exact_durations
from app.storyboard_batch import StoryboardBatch, creation_line, creation_response, dispatch_random_batch, insert_random_videos, random_video_templates, validate_batch_attribution
from app.storyboard_options import load_general_storyboard_options, resolve_genre_cast_policy
from app.usage_quota import reserve_video_admission

router = APIRouter(prefix="/api")


@router.get("/storyboards/general/options")
async def general_storyboard_options(user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    """通用分镜生成弹窗选项：曲风三级树 + 季节/年龄段/画面风格/画幅（管理后台可配，软删生效）。"""
    return await load_general_storyboard_options(db)


async def _create_general_task(
    db: AsyncSession,
    *,
    project_id: str,
    title: str,
    storyboard_type: str,
    status: str,
    extra_requirement: str,
    overall_prompt: str,
    config: dict,
    cast_ids: list[str],
    task_id: str | None = None,
) -> ProjectTaskModel:
    task = ProjectTaskModel(
        id=task_id or uid("task"),
        project_id=project_id,
        title=title,
        storyboard_type=storyboard_type,
        status=status,
        extra_requirement=extra_requirement,
        overall_prompt=overall_prompt,
        storyboard_config=config,
    )
    db.add(task)
    await db.flush()
    for index, human_id in enumerate(cast_ids):
        db.add(ProjectCastModel(id=uid("cast"), project_task_id=task.id, digital_human_id=human_id, sort_order=index))
    return task


def _validate_video_selection(model: AiModelModel, ratio: str, resolution: str) -> None:
    from ..all_in_one_catalog import VIDEO_MODEL_CODES

    caps = model.capabilities or {}
    if model.code not in VIDEO_MODEL_CODES:
        raise HTTPException(422, "该视频模型已退役，请选择当前视频目录中的模型")
    if ratio not in (caps.get("ratios") or [ratio]) or resolution not in (caps.get("resolutions") or [resolution]):
        raise HTTPException(422, "所选视频模型不支持当前画幅或清晰度")


@router.post("/projects/{project_id}/storyboards/general", status_code=201, dependencies=[Depends(validate_batch_attribution)])
async def create_general_storyboard(
    project_id: str,
    payload: GeneralStoryboardCreate,
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
    compact: bool = False,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict:
    await owned_project(db, user.id, project_id)
    batch = None
    if compact:
        batch = await StoryboardBatch.begin(db, user.id, project_id, "general", idempotency_key, payload)
        existing = await batch.replay(db)
        if existing:
            return existing
    for code, modality in [(payload.image_model, "image"), (payload.video_model, "video")]:
        model = (
            await db.execute(
                select(AiModelModel).where(AiModelModel.code == code, AiModelModel.modality == modality, AiModelModel.status == "active", AiModelModel.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
        if not model:
            label = {"chat": "文本", "image": "图片", "video": "视频", "audio": "音频"}.get(modality, "生成")
            raise HTTPException(422, f"不支持或已停用的{label}模型：{code}")
        if modality == "image":
            validate_image_selection(code, model.capabilities or {}, size=payload.ratio, resolution=payload.image_resolution)
        else:
            _validate_video_selection(model, payload.ratio, payload.resolution)
    total = payload.empty_shot_count + payload.character_shot_count
    if total < 1:
        raise HTTPException(422, "至少需要一个分镜")
    cast_policy = await resolve_genre_cast_policy(db, payload.genre, payload.secondary_category, payload.tertiary_category)
    cast_ids = list(dict.fromkeys(payload.digital_human_ids))
    cast_selection_mode = "manual" if cast_ids else "none"
    if payload.character_shot_count and not cast_ids:
        if cast_policy == "required":
            raise HTTPException(422, "当前分类必须手动选择至少一个角色")
    visible = await visible_humans(db, user.id, cast_ids)
    if len({item.id for item in visible}) != len(set(cast_ids)):
        raise HTTPException(422, "包含不可用角色")
    config = payload.model_dump(mode="json")
    config["digital_human_ids"] = cast_ids
    config["cast_policy"] = cast_policy
    config["cast_selection_mode"] = cast_selection_mode
    title_base = f"定制通用分镜-{utcnow().astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d-%H-%M-%S')}"
    try:
        durations = exact_durations(payload.total_duration, total, model.capabilities or {})
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    config["total_duration"] = sum(durations)
    text_models = None
    humans_by_id = {human.id: human for human in visible}
    selected_humans = [humans_by_id[cast_id] for cast_id in cast_ids]
    if compact:
        from ..custom_storyboard import enqueue_custom_outline, reserve_custom_batch_quota, wake_managed_storyboard

        text_models = await reserve_custom_batch_quota(db, user, payload.group_count, total)
        config.update(serverManaged=True, creationRequestDigest=batch.digest, creationBatchId=batch.id)
    results = []
    for group_index in range(payload.group_count):
        title = title_base if payload.group_count == 1 else f"{title_base}-{group_index + 1:02d}"
        group_config = {**config, "group_index": group_index + 1}
        task = await _create_general_task(
            db,
            project_id=project_id,
            task_id=batch.task_ids[group_index] if batch else None,
            title=title,
            storyboard_type="general",
            status="parsed",
            extra_requirement=payload.extra_requirement,
            overall_prompt=payload.overall_prompt,
            config=group_config,
            cast_ids=cast_ids,
        )
        group_lines = []
        for index, duration in enumerate(durations):
            line = StoryboardLineModel(
                id=uid("line"),
                project_task_id=task.id,
                sort_order=index,
                source="general",
                shot_type="empty",
                planned_duration=duration,
                scene_prompt="",
                shot_prompt="",
                shot_options={
                    "ratio": payload.ratio,
                    "resolution": payload.resolution,
                    "imageModel": payload.image_model,
                    "imageResolution": payload.image_resolution,
                    "videoModel": payload.video_model,
                    "duration": normalize_video_duration(duration, model.capabilities or {}),
                    "outlineStatus": "pending",
                },
                generation_status="pending",
            )
            db.add(line)
            group_lines.append(line)
        if compact:
            await enqueue_custom_outline(db, task, user, selected_humans, [line.id for line in group_lines], text_models)
        results.append(
            {
                "taskId": task.id,
                "projectId": project_id,
                "title": title,
                "status": task.status,
                "cast": cast_ids,
                "totalDuration": sum(durations),
                "storyboardConfig": task.storyboard_config,
                "lines": [creation_line(line) for line in group_lines] if not compact or group_index == 0 else [],
            }
        )
    await db.commit()
    if compact:
        await wake_managed_storyboard("general_outline")
    return creation_response(results, compact)


@router.post("/projects/{project_id}/storyboards/general/random", status_code=201, dependencies=[Depends(validate_batch_attribution)])
async def create_random_general_storyboard(
    project_id: str,
    payload: RandomGeneralStoryboardCreate,
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
    compact: bool = False,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict:
    """Create same-prompt text-to-video lines without outline or scene generation."""
    await owned_project(db, user.id, project_id)
    batch = None
    if compact:
        batch = await StoryboardBatch.begin(db, user.id, project_id, "general_random", idempotency_key, payload)
        existing = await batch.replay(db)
        if existing:
            return existing
    model = (
        await db.execute(
            select(AiModelModel).where(
                AiModelModel.code == payload.video_model,
                AiModelModel.modality == "video",
                AiModelModel.status == "active",
                AiModelModel.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if not model:
        raise HTTPException(422, f"不支持或已停用的视频模型：{payload.video_model}")
    _validate_video_selection(model, payload.ratio, payload.resolution)
    total = payload.empty_shot_count + payload.character_shot_count
    if total < 1:
        raise HTTPException(422, "至少需要一个分镜")
    try:
        durations = exact_durations(payload.total_duration, total, model.capabilities or {})
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    music_path = " / ".join(value for value in (payload.genre, payload.secondary_category, payload.tertiary_category) if value)
    common_prompt_parts = [
        f"音乐属性：{music_path}。",
    ]
    extra_requirement = payload.extra_requirement.strip()
    if extra_requirement:
        sentence_end = "" if extra_requirement.endswith(("。", "！", "？", ".", "!", "?", "…")) else "。"
        common_prompt_parts.append(f"额外要求：{extra_requirement}{sentence_end}")
    common_prompt = "".join(common_prompt_parts)
    empty_prompt = common_prompt + "【空镜】画面中不得出现人物、人影或可识别的人体主体；请自由设计环境、景物、光影与镜头运动。"
    # 随机通用分镜不在应用层预设人物身份、外貌或服装；视频模型仅依据用户输入
    # 自行生成内容。标记只用于让用户明确看到该镜没有代码拼装的人物设定。
    character_prompt = common_prompt + "【随机生成】"
    title_base = f"随机通用分镜-{utcnow().astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d-%H-%M-%S')}"
    config = {
        **payload.model_dump(mode="json"),
        "total_duration": sum(durations),
        "empty_prompt": empty_prompt,
        "character_prompt": character_prompt,
        "character_prompt_policy": "video_model_random_v3",
        "outlineSkipped": True,
    }
    if compact:
        config.update(serverManaged=True, creationRequestDigest=batch.digest, creationBatchId=batch.id)
    results = []
    # Evenly distribute empty shots across the timeline instead of placing all
    # environment shots at the beginning.
    empty_positions = {min(total - 1, int(index * total / payload.empty_shot_count)) for index in range(payload.empty_shot_count)} if payload.empty_shot_count else set()
    shot_types = ["empty" if index in empty_positions else "character" for index in range(total)]
    templates = []
    job_ids = []
    if compact:
        model, provider = await require_active_model(db, payload.video_model, "video")
        templates = await random_video_templates(db, user, payload, model, provider, durations, shot_types, {"empty": empty_prompt, "character": character_prompt})
        await reserve_video_admission(db, user.id, count=total * payload.group_count)
    for group_index in range(payload.group_count):
        title = title_base if payload.group_count == 1 else f"{title_base}-{group_index + 1:02d}"
        group_config = {**config, "group_index": group_index + 1}
        task = await _create_general_task(
            db,
            project_id=project_id,
            task_id=batch.task_ids[group_index] if batch else None,
            title=title,
            storyboard_type="general_random",
            status="ready",
            extra_requirement=payload.extra_requirement,
            overall_prompt=common_prompt,
            config=group_config,
            cast_ids=[],
        )
        group_lines = []
        for index, (duration, shot_type) in enumerate(zip(durations, shot_types, strict=True)):
            if shot_type == "empty":
                prompt = empty_prompt
            else:
                prompt = character_prompt
            options = {
                "ratio": payload.ratio,
                "resolution": payload.resolution,
                "videoModel": payload.video_model,
                "duration": normalize_video_duration(duration, model.capabilities or {}),
            }
            line = StoryboardLineModel(
                id=uid("line"),
                project_task_id=task.id,
                sort_order=index,
                source="general_random",
                shot_type=shot_type,
                planned_duration=duration,
                scene_prompt="",
                shot_prompt=prompt,
                shot_options=options,
                generation_status="succeeded",
            )
            db.add(line)
            group_lines.append(line)
        if compact:
            job_ids.extend(await insert_random_videos(db, user.id, task, group_lines, templates))
        results.append(
            {
                "taskId": task.id,
                "projectId": project_id,
                "title": title,
                "status": "ready",
                "cast": [],
                "totalDuration": sum(durations),
                "storyboardConfig": task.storyboard_config,
                "lines": [creation_line(line) for line in group_lines] if not compact or group_index == 0 else [],
            }
        )
    await db.commit()
    if compact:
        await dispatch_random_batch(job_ids, templates[0])
    return creation_response(results, compact)
