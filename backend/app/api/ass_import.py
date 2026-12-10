from __future__ import annotations

import asyncio
import json
import re
import tempfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ass_storyboard import group_cues, parse_ass
from app.auth import CurrentUser
from app.database import database_session
from app.generation_constraints import PROJECT_TASK_MAX_VIDEOS
from app.image_model_policy import validate_image_selection
from app.media_constraints import normalize_video_duration
from app.model_access import require_active_model
from app.models import ProjectAudioAssetModel, ProjectCastModel, ProjectModel, ProjectTaskModel, SongEmotionProfileModel, StoryboardLineModel, utcnow
from app.project_access import owned_project, uid, visible_humans
from app.schemas import VideoGenerationCreate
from app.storage import get_storage, safe_key
from app.upload_validation import ALLOWED_UPLOAD_TYPES
from app.video_requests import validate_video_references
from app.workspace.project_records import project_audio_json

router = APIRouter()

ASS_AUDIO_MAX_BYTES = 100 * 1024 * 1024


async def probe_audio_duration(content: bytes) -> float:
    with tempfile.TemporaryDirectory(prefix="mv-audio-probe-") as directory:
        path = Path(directory) / "audio.mp3"
        path.write_bytes(content)
        process = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-protocol_whitelist",
            "file,pipe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        from app.media_providers.archive import _communicate_bounded

        try:
            stdout, stderr = await _communicate_bounded(process, 30)
        except TimeoutError as exc:
            raise HTTPException(422, "音频解析超时") from exc
        if process.returncode != 0:
            raise HTTPException(422, f"MP3 文件无法解析：{stderr.decode(errors='ignore')[:120]}")
        try:
            duration = round(float(stdout.decode().strip()), 3)
        except ValueError as exc:
            raise HTTPException(422, "MP3 文件缺少有效时长") from exc
        if duration <= 0:
            raise HTTPException(422, "MP3 文件缺少有效时长")
        return duration


@router.post("/api/storyboards/ass")
async def create_ass_storyboard(
    user: CurrentUser,
    project_id: str = Form(...),
    song_id: str = Form(...),
    ass_file: UploadFile = File(...),
    audio_file: UploadFile | None = File(None),
    digital_human_ids: str = Form("[]"),
    extra_requirement: str = Form(""),
    ratio: Literal["16:9", "9:16", "4:3", "1:1"] = Form("16:9"),
    resolution: Literal["480p", "720p", "1080p", "4k"] = Form("480p"),
    image_model: str = Form("nano-banana-2.1-all-in-one"),
    image_resolution: Literal["1K", "1.5K", "2K", "4K"] = Form("1K"),
    video_model: str = Form("doubao-seedance-2.0-all-in-one"),
    db: AsyncSession = Depends(database_session),
) -> dict:
    await owned_project(db, user.id, project_id)
    selected_image_model, _ = await require_active_model(db, image_model, "image")
    validate_image_selection(image_model, selected_image_model.capabilities or {}, size=ratio, resolution=image_resolution)
    selected_video_model, _ = await require_active_model(db, video_model, "video")
    video_caps = selected_video_model.capabilities or {}
    validate_video_references(
        VideoGenerationCreate(model=video_model, prompt="ASS configuration", ratio=ratio, resolution=resolution, duration=normalize_video_duration(5, video_caps)), video_caps
    )
    if not ass_file.filename or not ass_file.filename.lower().endswith(".ass"):
        raise HTTPException(422, "仅支持 .ass 文件")
    number_candidates = list(dict.fromkeys(re.findall(r"(?<!\d)\d{5,}(?!\d)", ass_file.filename)))
    if not number_candidates:
        raise HTTPException(422, "ASS 文件名中未找到歌曲数字编号，请使用包含歌曲编号的文件名")
    profiles = list(
        (await db.execute(select(SongEmotionProfileModel).where(SongEmotionProfileModel.song_code.in_(number_candidates), SongEmotionProfileModel.deleted_at.is_(None))))
        .scalars()
        .all()
    )
    if not profiles:
        raise HTTPException(422, f"ASS 文件名中的编号 {', '.join(number_candidates)} 未匹配到歌曲情感标注数据")
    if len(profiles) > 1:
        raise HTTPException(422, "ASS 文件名包含多个可匹配的歌曲编号，请保留唯一编号")
    emotion = profiles[0]
    if song_id.strip() and song_id.strip() != emotion.song_code:
        raise HTTPException(422, f"输入的歌曲编号 {song_id.strip()} 与 ASS 文件名编号 {emotion.song_code} 不一致")
    emotion_context = {
        "songCode": emotion.song_code,
        "songName": emotion.song_name,
        "artists": emotion.artists,
        "primaryCategory": emotion.primary_category,
        "secondaryCategory": emotion.secondary_category,
        "tertiaryCategory": emotion.tertiary_category,
        "materialCategory": emotion.material_category,
        "seasons": emotion.seasons,
        "atmosphere": emotion.atmosphere,
    }
    content = await ass_file.read(5 * 1024 * 1024 + 1)
    if not content or len(content) > 5 * 1024 * 1024:
        raise HTTPException(422, "ASS 文件必须大于 0 且不超过 5MB")
    try:
        role_ids = json.loads(digital_human_ids)
        if not isinstance(role_ids, list) or not all(isinstance(value, str) for value in role_ids):
            raise ValueError
    except (json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(422, "digital_human_ids 必须是字符串数组") from exc
    visible = await visible_humans(db, user.id, role_ids)
    if len({item.id for item in visible}) != len(set(role_ids)):
        raise HTTPException(422, "包含不可用角色")
    try:
        cues, encoding = parse_ass(content)
        segments = group_cues(cues)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if len(segments) > PROJECT_TASK_MAX_VIDEOS:
        raise HTTPException(422, f"ASS 分镜将创建 {len(segments)} 条视频，每个子项目最多可创建 {PROJECT_TASK_MAX_VIDEOS} 条视频")
    project_audio: ProjectAudioAssetModel | None = None
    if audio_file and audio_file.filename:
        if not audio_file.filename.lower().endswith(".mp3") or (audio_file.content_type or "").lower().split(";", 1)[0] not in ALLOWED_UPLOAD_TYPES[".mp3"]:
            raise HTTPException(422, "审核音频仅支持 MP3 文件")
        audio_content = await audio_file.read(ASS_AUDIO_MAX_BYTES + 1)
        if not audio_content or len(audio_content) > ASS_AUDIO_MAX_BYTES:
            raise HTTPException(422, "MP3 文件必须大于 0 且不超过 100MB")
        audio_duration = await probe_audio_duration(audio_content)
    ass_url = await get_storage().put_bytes(safe_key(f"users/{user.id}/ass", ass_file.filename), content, ass_file.content_type)
    if audio_file and audio_file.filename:
        audio_url = await get_storage().put_bytes(
            safe_key(f"users/{user.id}/project-audio/{project_id}", audio_file.filename),
            audio_content,
            audio_file.content_type,
        )
        now = utcnow()
        await db.scalar(select(ProjectModel.id).where(ProjectModel.id == project_id).with_for_update())
        existing_audio = list(
            (
                await db.execute(
                    select(ProjectAudioAssetModel).where(
                        ProjectAudioAssetModel.project_id == project_id,
                        ProjectAudioAssetModel.user_id == user.id,
                        ProjectAudioAssetModel.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        for item in existing_audio:
            item.is_current = False
            item.deleted_at = now
        project_audio = ProjectAudioAssetModel(
            id=uid("paudio"),
            project_id=project_id,
            user_id=user.id,
            original_filename=audio_file.filename,
            audio_url=audio_url,
            mime_type=audio_file.content_type or "audio/mpeg",
            file_size=len(audio_content),
            duration_seconds=audio_duration,
            is_current=True,
        )
        db.add(project_audio)
    title = f"{emotion.song_name} – {emotion.song_code}"
    task = ProjectTaskModel(
        id=uid("task"),
        project_id=project_id,
        title=title,
        storyboard_type="ass",
        status="parsed",
        source_ass_url=ass_url,
        extra_requirement=extra_requirement.strip(),
        overall_prompt=extra_requirement.strip(),
        storyboard_config={
            "songId": emotion.song_code,
            "songEmotion": emotion_context,
            "ratio": ratio,
            "resolution": resolution,
            "imageModel": image_model,
            "imageResolution": image_resolution,
            "videoModel": video_model,
            "audioTrackVisible": bool(project_audio),
            "audioOffsetSeconds": 0,
            "meta": {"encoding": encoding, "dialogues": len(cues), "segments": len(segments)},
        },
    )
    db.add(task)
    await db.flush()
    for index, human_id in enumerate(role_ids):
        db.add(ProjectCastModel(id=uid("cast"), project_task_id=task.id, digital_human_id=human_id, sort_order=index))
    result_lines = []
    for index, value in enumerate(segments):
        source_duration = round(max(0.0, float(value.get("end") or 0) - float(value.get("start") or 0)), 2)
        gap_before = round(max(0.0, float(value.get("start") or 0) - float(segments[index - 1].get("end") or value.get("start") or 0)), 2) if index else 0.0
        gap_after = round(max(0.0, float(segments[index + 1].get("start") or value.get("end") or 0) - float(value.get("end") or 0)), 2) if index + 1 < len(segments) else 0.0
        planned_duration = float(normalize_video_duration(source_duration, video_model))
        shot_options = {
            "ratio": ratio,
            "resolution": resolution,
            "imageModel": image_model,
            "imageResolution": image_resolution,
            "videoModel": video_model,
            "duration": normalize_video_duration(source_duration, video_model),
            "materialDuration": source_duration,
            "segmentType": value.get("segmentType", "lyric"),
            "timelineLabel": value.get("timelineLabel") or value.get("lyrics", ""),
            "sourceDuration": source_duration,
            "gapBefore": gap_before,
            "gapAfter": gap_after,
            "gapAfterAllocation": "none",
            "outlineStatus": "pending",
        }
        line = StoryboardLineModel(
            id=uid("line"),
            project_task_id=task.id,
            sort_order=index,
            source="ass",
            shot_type="empty",
            lyrics=value.get("lyrics", ""),
            start_time=value.get("start"),
            end_time=value.get("end"),
            planned_duration=planned_duration,
            scene_prompt="",
            shot_prompt="",
            shot_options=shot_options,
            generation_status="pending",
        )
        db.add(line)
        await db.flush()
        result_lines.append(
            {
                **value,
                "id": line.id,
                "shotType": "empty",
                "plannedDuration": planned_duration,
                "shotOptions": shot_options,
                "scenePrompt": "",
                "shotPrompt": "",
                "digitalHumanIds": [],
                "generationStatus": "pending",
            }
        )
    await db.commit()
    return {
        "title": title,
        "cast": role_ids,
        "taskId": task.id,
        "projectId": project_id,
        "sourceAssUrl": ass_url,
        "status": "parsed",
        "songEmotion": emotion_context,
        "lines": result_lines,
        "projectAudio": project_audio_json(project_audio),
    }
