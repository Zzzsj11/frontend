from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.database import database_session
from app.generation_constraints import PROJECT_TASK_MAX_VIDEOS
from app.models import (
    GenerationJobModel,
    PromptOptimizationTaskModel,
    SceneAssetModel,
    ShotAssetModel,
    StoryboardLineCastModel,
    StoryboardLineModel,
    UserModel,
    VoiceAssetModel,
    utcnow,
)
from app.project_access import owned_line, owned_task, uid, visible_humans
from app.schemas import ReorderLines, StoryboardLineCreate, StoryboardLineUpdate
from app.storage import is_user_owned_tos_url
from app.storyboards.line_read import line_json

router = APIRouter(prefix="/api")


@router.post("/tasks/{task_id}/storyboard/lines", status_code=201)
async def create_line(task_id: str, payload: StoryboardLineCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    task = await owned_task(db, user.id, task_id)
    from ..task_video_model import lock_video_task

    await lock_video_task(db, task_id)
    await db.refresh(task)
    count, last_position = (
        await db.execute(
            select(func.count(), func.max(StoryboardLineModel.sort_order)).where(StoryboardLineModel.project_task_id == task_id, StoryboardLineModel.deleted_at.is_(None))
        )
    ).one()
    if count >= PROJECT_TASK_MAX_VIDEOS:
        raise HTTPException(409, f"每个子项目最多可创建 {PROJECT_TASK_MAX_VIDEOS} 条视频")
    if payload.source == "creative":
        if payload.shot_type != "creative" or not payload.original_prompt.strip() or not payload.optimized_prompt.strip():
            raise HTTPException(422, "创意分镜必须包含原始提示词和优化提示词")
        if payload.digital_human_ids:
            raise HTTPException(422, "创意分镜不使用项目人物引用")
    if any(not is_user_owned_tos_url(str(item.get("url") or ""), user.id) for item in payload.reference_media):
        raise HTTPException(422, "分镜参考素材必须属于当前用户")
    if payload.optimization_task_id:
        optimization = await db.get(PromptOptimizationTaskModel, payload.optimization_task_id)
        if not optimization or optimization.user_id != user.id or optimization.deleted_at is not None:
            raise HTTPException(422, "提示词优化任务不存在或不属于当前用户")
    visible = await visible_humans(db, user.id, payload.digital_human_ids)
    if len({item.id for item in visible}) != len(set(payload.digital_human_ids)):
        raise HTTPException(422, "包含不可用角色")
    data = payload.model_dump(exclude={"digital_human_ids"})
    if payload.source != "creative":
        data["shot_options"] = {**((task.storyboard_config or {}).get("videoModelDefaults") or {}), **data.get("shot_options", {})}
    line = StoryboardLineModel(
        id=uid("line"), project_task_id=task_id, sort_order=last_position + 1 if last_position is not None else 0, generation_status="succeeded", generated_at=utcnow(), **data
    )
    db.add(line)
    await db.flush()
    for index, human_id in enumerate(payload.digital_human_ids):
        db.add(StoryboardLineCastModel(id=uid("linecast"), storyboard_line_id=line.id, digital_human_id=human_id, sort_order=index))
    await db.commit()
    return await line_json(db, line, payload.digital_human_ids)


@router.patch("/storyboard-lines/{line_id}")
async def update_line(line_id: str, payload: StoryboardLineUpdate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    line = await owned_line(db, user.id, line_id)
    if payload.reference_media is not None:
        if any(not is_user_owned_tos_url(str(item.get("url") or ""), user.id) for item in payload.reference_media):
            raise HTTPException(422, "创意分镜参考素材必须属于当前用户")
    if payload.optimization_task_id is not None:
        optimization = await db.get(PromptOptimizationTaskModel, payload.optimization_task_id)
        if not optimization or optimization.user_id != user.id or optimization.deleted_at is not None:
            raise HTTPException(422, "提示词优化任务不存在或不属于当前用户")
    data = payload.model_dump(exclude_unset=True, exclude={"digital_human_ids"})
    for key, value in data.items():
        setattr(line, key, value)
    # A manual replacement resolves a failed prompt, while retaining its job history.
    if line.generation_status == "failed" and {"scene_prompt", "shot_prompt"}.intersection(data) and (line.scene_prompt or "").strip() and (line.shot_prompt or "").strip():
        line.generation_status, line.generation_error = "succeeded", None
        line.generated_at = utcnow()
    if payload.digital_human_ids is not None:
        visible = await visible_humans(db, user.id, payload.digital_human_ids)
        if len({item.id for item in visible}) != len(set(payload.digital_human_ids)):
            raise HTTPException(422, "包含不可用角色")
        old = list(
            (await db.execute(select(StoryboardLineCastModel).where(StoryboardLineCastModel.storyboard_line_id == line.id, StoryboardLineCastModel.deleted_at.is_(None))))
            .scalars()
            .all()
        )
        for item in old:
            item.deleted_at = utcnow()
        for index, human_id in enumerate(payload.digital_human_ids):
            db.add(StoryboardLineCastModel(id=uid("linecast"), storyboard_line_id=line.id, digital_human_id=human_id, sort_order=index))
    await db.commit()
    return await line_json(db, line)


@router.put("/storyboard-lines/{line_id}/current-shot/{asset_id}")
async def select_current_shot(line_id: str, asset_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    # 与受理事务串行；素材 ZIP 的最终选版在 worker 开始打包时读取。
    await db.execute(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    line = await owned_line(db, user.id, line_id)
    await db.execute(select(StoryboardLineModel.id).where(StoryboardLineModel.id == line.id).with_for_update())
    asset = await db.scalar(
        select(ShotAssetModel).where(
            ShotAssetModel.id == asset_id,
            ShotAssetModel.storyboard_line_id == line.id,
            ShotAssetModel.deleted_at.is_(None),
            ShotAssetModel.status == "ready",
        )
    )
    if not asset or not asset.video_url:
        raise HTTPException(404, "可选用的视频不存在")
    await db.execute(
        update(ShotAssetModel)
        .where(
            ShotAssetModel.storyboard_line_id == line.id,
            ShotAssetModel.deleted_at.is_(None),
        )
        .values(is_current=ShotAssetModel.id == asset.id)
    )
    await db.commit()
    return {"lineId": line.id, "assetId": asset.id}


@router.delete("/storyboard-lines/{line_id}")
async def delete_line(line_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    line = await owned_line(db, user.id, line_id)
    now = utcnow()
    line.deleted_at = now
    for model in (StoryboardLineCastModel, SceneAssetModel, ShotAssetModel, VoiceAssetModel):
        await db.execute(update(model).where(model.storyboard_line_id == line.id, model.deleted_at.is_(None)).values(deleted_at=now))
    await db.execute(update(GenerationJobModel).where(GenerationJobModel.storyboard_line_id == line.id, GenerationJobModel.deleted_at.is_(None)).values(deleted_at=now))
    await db.commit()
    return {"ok": True}


@router.post("/tasks/{task_id}/storyboard/reorder")
async def reorder_lines(task_id: str, payload: ReorderLines, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    await owned_task(db, user.id, task_id)
    lines = list((await db.execute(select(StoryboardLineModel).where(StoryboardLineModel.project_task_id == task_id, StoryboardLineModel.deleted_at.is_(None)))).scalars().all())
    if {line.id for line in lines} != set(payload.line_ids):
        raise HTTPException(422, "分镜列表不完整或包含其他任务的分镜")
    by_id = {line.id: line for line in lines}
    for index, line_id in enumerate(payload.line_ids):
        by_id[line_id].sort_order = index
    await db.commit()
    return {"ok": True}


@router.get("/tasks/{task_id}/storyboard-lines/{line_id}")
async def get_storyboard_line(task_id: str, line_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    """单行全量（含完整资产历史）：生成落定后的增量合并 / 详情弹窗懒加载历史版本（P2）。"""
    task = await owned_task(db, user.id, task_id)
    line = await owned_line(db, user.id, line_id)
    if line.project_task_id != task.id:
        raise HTTPException(422, "分镜不属于指定子项目")
    return await line_json(db, line)
