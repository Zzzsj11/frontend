from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.auth import CurrentUser
from app.database import database_session
from app.models import (
    GenerationJobModel,
    ProjectAudioAssetModel,
    ProjectCastModel,
    SceneAssetModel,
    ShotAssetModel,
    StoryboardLineCastModel,
    StoryboardLineModel,
    VoiceAssetModel,
    utcnow,
)
from app.project_access import owned_task
from app.schemas import AudioTrackUpdate, TaskUpdate
from app.storyboard_batch_progress import batch_progress
from app.storyboards.line_read import _line_json_from_assets, asset_read_query, shot_job_elapsed
from app.workspace.project_records import project_audio_json, soft_delete_task_tree, task_json

router = APIRouter(prefix="/api")


@router.get("/tasks/{task_id}/storyboard-batch-progress")
async def get_storyboard_batch_progress(task_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    task = await owned_task(db, user.id, task_id)
    return await batch_progress(db, user.id, task)


@router.get("/tasks/{task_id}")
async def get_task(task_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session), history: bool = True) -> dict:
    task = await owned_task(db, user.id, task_id)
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
    cast = list(
        (await db.execute(select(ProjectCastModel).where(ProjectCastModel.project_task_id == task.id, ProjectCastModel.deleted_at.is_(None)).order_by(ProjectCastModel.sort_order)))
        .scalars()
        .all()
    )
    line_cast = list(
        (
            await db.execute(
                select(StoryboardLineCastModel)
                .where(StoryboardLineCastModel.storyboard_line_id.in_([line.id for line in lines]) if lines else False, StoryboardLineCastModel.deleted_at.is_(None))
                .order_by(StoryboardLineCastModel.storyboard_line_id, StoryboardLineCastModel.sort_order, StoryboardLineCastModel.id)
            )
        )
        .scalars()
        .all()
    )
    casts: dict[str, list[str]] = {}
    for link in line_cast:
        casts.setdefault(link.storyboard_line_id, []).append(link.digital_human_id)
    # P2 切换路径瘦身：history=false 只读取当前资产，历史数量单独 GROUP BY 统计，
    # 避免已完成任务的全部历史媒体对象进入 ORM 和 Python 内存。
    line_ids = [line.id for line in lines]
    asset_counts: dict[str, dict[str, int]] = {"scene": {}, "shot": {}, "voice": {}, "availableVideo": {}}

    async def _asset_rows(model, kind: str):
        conditions = [
            model.storyboard_line_id.in_(line_ids) if line_ids else False,
            model.deleted_at.is_(None),
        ]
        if not history:
            counts = select(model.storyboard_line_id, func.count().label("versions"))
            if model is ShotAssetModel:
                counts = counts.add_columns(func.count().filter(model.video_url != "").label("available"))
            count_rows = (await db.execute(counts.where(*conditions).group_by(model.storyboard_line_id))).all()
            asset_counts[kind] = {row.storyboard_line_id: row.versions for row in count_rows}
            if model is ShotAssetModel:
                asset_counts["availableVideo"] = {row.storyboard_line_id: row.available for row in count_rows}
            conditions.append(model.is_current.is_(True))
        return list((await db.execute(asset_read_query(model).where(*conditions).order_by(model.created_at))).scalars().all())

    scenes_by_line: dict[str, list[SceneAssetModel]] = {}
    for asset in await _asset_rows(SceneAssetModel, "scene"):
        scenes_by_line.setdefault(asset.storyboard_line_id, []).append(asset)
    shots_by_line: dict[str, list[ShotAssetModel]] = {}
    for asset in await _asset_rows(ShotAssetModel, "shot"):
        shots_by_line.setdefault(asset.storyboard_line_id, []).append(asset)
    voices_by_line: dict[str, list[VoiceAssetModel]] = {}
    for asset in await _asset_rows(VoiceAssetModel, "voice"):
        voices_by_line.setdefault(asset.storyboard_line_id, []).append(asset)
    generation_job_ids = {asset.generation_job_id for assets in shots_by_line.values() for asset in assets if asset.generation_job_id}
    job_elapsed = await shot_job_elapsed(db, generation_job_ids)
    ranked = (
        select(
            GenerationJobModel.id,
            func.row_number().over(partition_by=GenerationJobModel.storyboard_line_id, order_by=(GenerationJobModel.created_at.desc(), GenerationJobModel.id.desc())).label("rank"),
        )
        .where(GenerationJobModel.storyboard_line_id.in_(line_ids), GenerationJobModel.kind == "storyboard_line", GenerationJobModel.deleted_at.is_(None))
        .subquery()
    )
    latest_rows = (
        await db.scalars(
            select(GenerationJobModel)
            .join(ranked, ranked.c.id == GenerationJobModel.id)
            .where(ranked.c.rank == 1)
            .options(load_only(GenerationJobModel.id, GenerationJobModel.storyboard_line_id, GenerationJobModel.created_at, GenerationJobModel.finished_at))
        )
    ).all()
    latest_prompt_job = {row.storyboard_line_id: row for row in latest_rows}
    project_audio = (
        await db.execute(
            select(ProjectAudioAssetModel).where(
                ProjectAudioAssetModel.project_id == task.project_id,
                ProjectAudioAssetModel.user_id == user.id,
                ProjectAudioAssetModel.is_current.is_(True),
                ProjectAudioAssetModel.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    return {
        **task_json(task),
        "projectAudio": project_audio_json(project_audio),
        "cast": [item.digital_human_id for item in cast],
        "lines": [
            _line_json_from_assets(
                line,
                casts.get(line.id, []),
                scenes_by_line.get(line.id, []),
                shots_by_line.get(line.id, []),
                voices_by_line.get(line.id, []),
                include_history=history,
                asset_counts={
                    "scene": asset_counts["scene"].get(line.id, 0),
                    "shot": asset_counts["shot"].get(line.id, 0),
                    "voice": asset_counts["voice"].get(line.id, 0),
                    "availableVideo": asset_counts["availableVideo"].get(line.id, 0),
                }
                if not history
                else None,
                job_elapsed_seconds=job_elapsed,
                prompt_job=latest_prompt_job.get(line.id),
            )
            for line in lines
        ],
    }


@router.patch("/tasks/{task_id}/audio-track")
async def update_audio_track(task_id: str, payload: AudioTrackUpdate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    task = await owned_task(db, user.id, task_id)
    await db.refresh(task, with_for_update=True)
    task.storyboard_config = {**(task.storyboard_config or {}), **payload.model_dump()}
    await db.commit()
    return payload.model_dump()


@router.patch("/tasks/{task_id}")
async def update_task(task_id: str, payload: TaskUpdate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    item = await owned_task(db, user.id, task_id)
    changes = payload.model_dump(exclude_unset=True)
    if "storyboard_config" in changes:
        await db.refresh(item, with_for_update=True)
        submitted = dict(changes["storyboard_config"] or {})
        for server_field in ("creationRequestDigest", "creationBatchId", "serverManaged"):
            submitted.pop(server_field, None)
        changes["storyboard_config"] = {**(item.storyboard_config or {}), **submitted}
    for key, value in changes.items():
        setattr(item, key, value)
    await db.commit()
    await db.refresh(item)
    return task_json(item)


@router.delete("/tasks/{task_id}")
async def delete_task(task_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    item = await owned_task(db, user.id, task_id)
    await soft_delete_task_tree(db, [item.id], utcnow())
    await db.commit()
    return {"ok": True}
