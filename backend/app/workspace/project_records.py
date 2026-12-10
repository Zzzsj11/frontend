from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    GenerationJobModel,
    MaterialExportModel,
    ProjectAudioAssetModel,
    ProjectCastModel,
    ProjectModel,
    ProjectTaskModel,
    SceneAssetModel,
    ShotAssetModel,
    StoryboardLineCastModel,
    StoryboardLineModel,
    VoiceAssetModel,
)


async def soft_delete_task_tree(db: AsyncSession, task_ids: list[str], now) -> None:
    if not task_ids:
        return
    line_ids = list(
        (await db.execute(select(StoryboardLineModel.id).where(StoryboardLineModel.project_task_id.in_(task_ids), StoryboardLineModel.deleted_at.is_(None)))).scalars().all()
    )
    await db.execute(update(ProjectTaskModel).where(ProjectTaskModel.id.in_(task_ids), ProjectTaskModel.deleted_at.is_(None)).values(deleted_at=now))
    await db.execute(update(ProjectCastModel).where(ProjectCastModel.project_task_id.in_(task_ids), ProjectCastModel.deleted_at.is_(None)).values(deleted_at=now))
    await db.execute(update(MaterialExportModel).where(MaterialExportModel.project_task_id.in_(task_ids), MaterialExportModel.deleted_at.is_(None)).values(deleted_at=now))
    await db.execute(update(GenerationJobModel).where(GenerationJobModel.project_task_id.in_(task_ids), GenerationJobModel.deleted_at.is_(None)).values(deleted_at=now))
    if line_ids:
        await db.execute(update(StoryboardLineModel).where(StoryboardLineModel.id.in_(line_ids), StoryboardLineModel.deleted_at.is_(None)).values(deleted_at=now))
        for model in (StoryboardLineCastModel, SceneAssetModel, ShotAssetModel, VoiceAssetModel):
            column = model.storyboard_line_id
            await db.execute(update(model).where(column.in_(line_ids), model.deleted_at.is_(None)).values(deleted_at=now))


def project_json(item: ProjectModel, tasks: list[ProjectTaskModel] = []) -> dict:
    return {
        "id": item.id,
        "name": item.name,
        "artist": item.artist,
        "songCode": item.song_code,
        "description": item.description,
        "status": item.status,
        "coverUrl": item.cover_url,
        "updatedAt": item.updated_at.isoformat(),
        "tasks": [task_json(task) for task in tasks],
    }


def task_json(item: ProjectTaskModel) -> dict:
    return {
        "id": item.id,
        "projectId": item.project_id,
        "title": item.title,
        "storyboardType": item.storyboard_type,
        "status": item.status,
        "sourceAssUrl": item.source_ass_url,
        "extraRequirement": item.extra_requirement,
        "overallPrompt": item.overall_prompt,
        "storyboardConfig": item.storyboard_config,
        "updatedAt": item.updated_at.isoformat(),
    }


def project_audio_json(item: ProjectAudioAssetModel | None) -> dict | None:
    if not item:
        return None
    return {
        "id": item.id,
        "projectId": item.project_id,
        "filename": item.original_filename,
        "url": item.audio_url,
        "mimeType": item.mime_type,
        "fileSize": item.file_size,
        "duration": item.duration_seconds,
    }
