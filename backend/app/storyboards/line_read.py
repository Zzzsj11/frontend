from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, load_only

from app.generation_timing import generation_elapsed_seconds
from app.models import GenerationJobModel, SceneAssetModel, ShotAssetModel, StoryboardLineCastModel, StoryboardLineModel, VoiceAssetModel


def _storyboard_error_summary(error: str | None) -> str | None:
    if not error:
        return None
    lowered = error.lower()
    if "deadlock detected" in lowered or "deadlockdetectederror" in lowered:
        return "系统并发写入冲突，可重新生成"
    if "timeout" in lowered or "timed out" in lowered or "超时" in error:
        return "生成超时，可重新生成"
    return "提示词生成失败，请查看详情"


def _line_json_from_assets(
    line: StoryboardLineModel,
    cast: list[str],
    scenes: list[SceneAssetModel],
    shots: list[ShotAssetModel],
    voices: list[VoiceAssetModel],
    *,
    include_history: bool = True,
    asset_counts: dict[str, int] | None = None,
    job_elapsed_seconds: dict[str, float | None] | None = None,
    prompt_job: GenerationJobModel | None = None,
) -> dict:
    """组装单行脚本 JSON（纯函数，资产由调用方预取）。

    include_history=False 时每类资产只回传当前选用项并附历史版本计数（P2 响应裁剪；
    完整历史经 GET /tasks/{task_id}/storyboard-lines/{line_id} 按需获取）。
    """
    scene_items = [{"id": a.id, "imageUrl": a.image_thumbnail_url or a.image_url, "originalImageUrl": a.image_url, "isCurrent": a.is_current} for a in scenes]
    shot_items = [
        {
            "id": a.id,
            "coverUrl": a.cover_thumbnail_url or a.cover_url,
            "originalCoverUrl": a.cover_url,
            "videoUrl": a.video_url,
            "generationJobId": a.generation_job_id,
            "generationElapsedSeconds": (job_elapsed_seconds or {}).get(a.generation_job_id) if a.generation_job_id else None,
            "model": a.model_code,
            "duration": a.duration,
            "resolution": a.resolution,
            "requestedResolution": a.requested_resolution,
            "providerResolution": a.provider_resolution,
            "actualWidth": a.actual_width,
            "actualHeight": a.actual_height,
            "fps": a.fps,
            "codec": a.codec,
            "actualDuration": a.actual_duration,
            "fileSize": a.file_size,
            "ratio": a.ratio,
            "isCurrent": a.is_current,
        }
        for a in shots
    ]
    voice_items = [{"id": a.id, "url": a.audio_url, "duration": a.duration, "isCurrent": a.is_current} for a in voices]
    payload = {
        "id": line.id,
        "source": line.source,
        "shotType": line.shot_type,
        "plannedDuration": line.planned_duration,
        "lyrics": line.lyrics,
        "lyricsZh": line.lyrics_zh,
        "start": line.start_time,
        "end": line.end_time,
        "scenePrompt": line.scene_prompt,
        "shotPrompt": line.shot_prompt,
        "originalPrompt": line.original_prompt,
        "optimizedPrompt": line.optimized_prompt,
        "referenceMedia": line.reference_media,
        "optimizerProvider": line.optimizer_provider,
        "optimizationTaskId": line.optimization_task_id,
        "shotOptions": line.shot_options,
        "generationStatus": line.generation_status,
        "generationError": line.generation_error,
        "generationErrorSummary": _storyboard_error_summary(line.generation_error),
        "generationJobId": prompt_job.id if prompt_job else None,
        "generationStartedAt": prompt_job.created_at.isoformat() if prompt_job else None,
        "generationFailedAt": prompt_job.finished_at.isoformat() if prompt_job and prompt_job.finished_at else None,
        "generationAttempt": line.generation_attempt,
        "generatedAt": line.generated_at.isoformat() if line.generated_at else None,
        "digitalHumanIds": cast,
        "sceneAssets": scene_items,
        "shotAssets": shot_items,
        "availableVideoCount": asset_counts["availableVideo"] if asset_counts is not None else sum(bool(shot.video_url) for shot in shots),
        "voiceAssets": voice_items,
    }
    if not include_history:
        payload["sceneAssets"] = [item for item in scene_items if item["isCurrent"]]
        payload["shotAssets"] = [item for item in shot_items if item["isCurrent"]]
        payload["voiceAssets"] = [item for item in voice_items if item["isCurrent"]]
        payload["sceneAssetCount"] = (asset_counts or {}).get("scene", len(scenes))
        # Earlier compact clients use shotAssetCount to count playable videos.
        payload["shotAssetCount"] = payload["availableVideoCount"]
        payload["shotVersionCount"] = (asset_counts or {}).get("shot", len(shots))
        payload["voiceAssetCount"] = (asset_counts or {}).get("voice", len(voices))
    return payload


def asset_read_query(model):
    # Prompt text and voice configuration belong to generation, not the media response.
    unused = model.voice_config if model is VoiceAssetModel else model.prompt
    return select(model).options(defer(unused))


async def shot_job_elapsed(db: AsyncSession, job_ids: set[str]) -> dict:
    if not job_ids:
        return {}
    job = GenerationJobModel
    rows = await db.execute(select(job.id, job.created_at, job.started_at, job.finished_at).where(job.id.in_(job_ids)))
    return {row.id: generation_elapsed_seconds(created_at=row.created_at, started_at=row.started_at, finished_at=row.finished_at) for row in rows}


async def line_json(db: AsyncSession, line: StoryboardLineModel, cast: list[str] | None = None) -> dict:
    if cast is None:
        cast = list(
            await db.scalars(
                select(StoryboardLineCastModel.digital_human_id)
                .where(StoryboardLineCastModel.storyboard_line_id == line.id, StoryboardLineCastModel.deleted_at.is_(None))
                .order_by(StoryboardLineCastModel.sort_order, StoryboardLineCastModel.id)
            )
        )
    scenes = list(
        (
            await db.execute(
                asset_read_query(SceneAssetModel).where(SceneAssetModel.storyboard_line_id == line.id, SceneAssetModel.deleted_at.is_(None)).order_by(SceneAssetModel.created_at)
            )
        )
        .scalars()
        .all()
    )
    shots = list(
        (
            await db.execute(
                asset_read_query(ShotAssetModel).where(ShotAssetModel.storyboard_line_id == line.id, ShotAssetModel.deleted_at.is_(None)).order_by(ShotAssetModel.created_at)
            )
        )
        .scalars()
        .all()
    )
    voices = list(
        (
            await db.execute(
                asset_read_query(VoiceAssetModel).where(VoiceAssetModel.storyboard_line_id == line.id, VoiceAssetModel.deleted_at.is_(None)).order_by(VoiceAssetModel.created_at)
            )
        )
        .scalars()
        .all()
    )
    job_ids = {asset.generation_job_id for asset in shots if asset.generation_job_id}
    job_elapsed = await shot_job_elapsed(db, job_ids)
    prompt_job = (
        await db.execute(
            select(GenerationJobModel)
            .options(load_only(GenerationJobModel.id, GenerationJobModel.created_at, GenerationJobModel.finished_at))
            .where(
                GenerationJobModel.storyboard_line_id == line.id,
                GenerationJobModel.kind == "storyboard_line",
                GenerationJobModel.deleted_at.is_(None),
            )
            .order_by(GenerationJobModel.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return _line_json_from_assets(line, cast, scenes, shots, voices, job_elapsed_seconds=job_elapsed, prompt_job=prompt_job)
