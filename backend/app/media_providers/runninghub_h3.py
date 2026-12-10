from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.jobs import Job, jobs
from app.media_providers import archive, errors, polling
from app.runninghub import RunningHubError
from app.runninghub import query_task as runninghub_query_task
from app.runninghub import submit_first_frame_task as runninghub_submit_first_frame_task
from app.runninghub import submit_first_last_frame_task as runninghub_submit_first_last_frame_task
from app.runninghub import submit_reference_task as runninghub_submit_reference_task
from app.runninghub import submit_text_task as runninghub_submit_text_task
from app.runninghub import upload_media as runninghub_upload_media
from app.schemas import VideoGenerationCreate

H3_REFERENCE_FILE_MAX_BYTES = 100 * 1024 * 1024


def _h3_aspect_ratio(ratio: str) -> str:
    return {
        "16:9": "16:9 (Widescreen)",
        "9:16": "9:16 (Portrait)",
        "1:1": "1:1 (Square)",
        "4:3": "4:3 (Classic)",
    }.get(ratio, "16:9 (Widescreen)")


def _h3_first_frame_aspect_ratio(ratio: str) -> str:
    return {
        "16:9": "16:9 (Widescreen)",
        "9:16": "9:16 (Portrait Widescreen)",
        "1:1": "1:1 (Square)",
        "4:3": "4:3 (Classic)",
    }.get(ratio, "16:9 (Widescreen)")


def _h3_megapixels(resolution: str, capabilities: dict[str, Any] | None = None) -> tuple[float, float]:
    configured = (capabilities or {}).get("providerResolutionMap") or {}
    item = configured.get(resolution)
    if isinstance(item, dict) and item.get("stage1") is not None and item.get("stage2") is not None:
        return float(item["stage1"]), float(item["stage2"])
    return {
        "480p": (0.2, 0.4),
        "720p": (0.4, 0.9),
        "1080p": (0.9, 1.8),
    }.get(resolution, (0.4, 0.9))


async def _poll_runninghub(job: Job) -> dict[str, Any]:
    async for data in polling._video_task_updates(job, lambda: runninghub_query_task(job.provider_task_id or ""), "RunningHub", errors=(RunningHubError,)):
        status = str(data.get("status") or "").upper()
        await jobs.update_progress(job, job.progress + 3)
        if status == "SUCCESS":
            return data
        if status in {"FAILED", "CANCELLED"} or "FAIL" in status:
            reason = data.get("errorMessage") or data.get("failedReason") or f"H3 生成任务状态：{status}"
            raise errors.ProviderError(f"H3 生成失败：{reason}")


async def _h3_media_duration(content: bytes, suffix: str) -> float:
    with tempfile.NamedTemporaryFile(suffix=suffix or ".bin") as handle:
        handle.write(content)
        handle.flush()
        process = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-protocol_whitelist",
            "file,pipe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            handle.name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await archive._communicate_bounded(process)
    if process.returncode != 0:
        raise errors.ProviderError(f"H3 参考媒体无法读取时长：{stderr.decode(errors='ignore')[:200]}")
    try:
        return float(stdout.decode().strip())
    except ValueError as exc:
        raise errors.ProviderError("H3 参考媒体未返回有效时长") from exc


async def _upload_h3_reference(url: str, kind: str, index: int) -> tuple[str, float | None]:
    try:
        async with httpx.AsyncClient(timeout=180, follow_redirects=True) as client:
            response = await client.get(url)
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise errors.ProviderError(f"H3 参考{kind}下载失败：{exc}") from exc
    content = response.content
    if len(content) > H3_REFERENCE_FILE_MAX_BYTES:
        raise errors.ProviderError(f"H3 单个参考{kind}不能超过 100MB")
    suffix = Path(urlparse(url).path).suffix.lower() or {"图片": ".png", "视频": ".mp4", "音频": ".wav"}[kind]
    media_duration = await _h3_media_duration(content, suffix) if kind in {"视频", "音频"} else None
    uploaded = await runninghub_upload_media(content, f"h3-{kind}-{index}{suffix}")
    file_name = str(uploaded.get("fileName") or "")
    if not file_name:
        raise errors.ProviderError(f"H3 参考{kind}上传成功但未返回文件名")
    return file_name, media_duration


def _validate_h3_reference_durations(kind: str, durations: list[float]) -> None:
    for value in durations:
        if not 2 <= value <= 15:
            raise errors.ProviderError(f"H3 每段参考{kind}时长必须为 2–15 秒，检测到 {value:.2f} 秒")
    if sum(durations) > 15.05:
        raise errors.ProviderError(f"H3 参考{kind}总时长不能超过 15 秒，当前为 {sum(durations):.2f} 秒")


async def generate_h3_video(request: VideoGenerationCreate, job: Job) -> dict[str, Any]:
    images = [url.strip() for url in request.image_urls if url.strip()]
    videos = [url.strip() for url in request.video_urls if url.strip()]
    audios = [url.strip() for url in request.audio_urls if url.strip()]
    mode = str((job.request or {}).get("_h3Mode") or request.h3_mode)
    if mode == "auto":
        mode = "reference" if images or videos or audios else "text"
    stage1, stage2 = _h3_megapixels(request.resolution, ((job.request or {}).get("_capabilities") or {}))
    try:
        if mode == "text":
            await jobs.mark_provider_submitting(job)
            created = await runninghub_submit_text_task(
                prompt=request.prompt,
                duration=float(request.duration),
                aspect_ratio=_h3_first_frame_aspect_ratio(request.ratio),
                megapixels=stage2,
                generate_audio=request.generate_audio,
            )
        elif mode == "first_frame":
            if len(images) != 1 or videos or audios:
                raise errors.ProviderError("H3 首帧模式必须且只能提供 1 张图片")
            image_name, _ = await _upload_h3_reference(images[0], "图片", 1)
            await jobs.mark_provider_submitting(job)
            created = await runninghub_submit_first_frame_task(
                prompt=request.prompt,
                duration=float(request.duration),
                aspect_ratio=_h3_first_frame_aspect_ratio(request.ratio),
                image=image_name,
                megapixels=stage2,
                generate_audio=request.generate_audio,
            )
        elif mode == "first_last":
            if len(images) != 2 or videos or audios:
                raise errors.ProviderError("H3 首尾帧模式必须且只能提供首帧、尾帧两张图片")
            uploaded = [await _upload_h3_reference(url, "图片", index) for index, url in enumerate(images, 1)]
            await jobs.mark_provider_submitting(job)
            created = await runninghub_submit_first_last_frame_task(
                prompt=request.prompt,
                duration=float(request.duration),
                aspect_ratio=_h3_first_frame_aspect_ratio(request.ratio),
                first_image=uploaded[0][0],
                last_image=uploaded[1][0],
                megapixels=stage2,
                generate_audio=request.generate_audio,
            )
        else:
            if audios and not (images or videos):
                raise errors.ProviderError("H3 Ref2VA 音频不能作为唯一输入，必须同时提供图片或视频")
            image_uploads = [await _upload_h3_reference(url, "图片", index) for index, url in enumerate(images, 1)]
            video_uploads = [await _upload_h3_reference(url, "视频", index) for index, url in enumerate(videos, 1)]
            audio_uploads = [await _upload_h3_reference(url, "音频", index) for index, url in enumerate(audios, 1)]
            _validate_h3_reference_durations("视频", [duration for _, duration in video_uploads if duration is not None])
            _validate_h3_reference_durations("音频", [duration for _, duration in audio_uploads if duration is not None])
            await jobs.mark_provider_submitting(job)
            created = await runninghub_submit_reference_task(
                prompt=request.prompt,
                duration=float(request.duration),
                aspect_ratio=_h3_aspect_ratio(request.ratio),
                images=[name for name, _ in image_uploads],
                videos=[name for name, _ in video_uploads],
                audios=[name for name, _ in audio_uploads],
                stage1_megapixels=stage1,
                stage2_megapixels=stage2,
                generate_audio=request.generate_audio,
            )
    except RunningHubError as exc:
        raise errors.ProviderError(f"H3 提交失败：{exc}") from exc
    task_id = str(created.get("taskId") or "")
    if not task_id:
        raise errors.ProviderError("H3 提交成功但未返回 taskId")
    await jobs.set_provider_task(job, "runninghub", task_id)
    return await _store_h3_video_result(job, await _poll_runninghub(job))


async def _store_h3_video_result(job: Job, data: dict[str, Any]) -> dict[str, Any]:
    outputs = [item for item in (data.get("results") or []) if item.get("url")]
    output = next((item for item in outputs if str(item.get("outputType") or "").lower() == "mp4"), outputs[0] if outputs else None)
    if not output:
        raise errors.ProviderError("H3 生成成功但未返回视频地址")
    task_id = job.provider_task_id or str(data.get("taskId") or "")
    source_url = str(output["url"])
    owner_prefix = f"users/{job.user_id}/generated"
    stored_url = await archive._archive_h3_video_to_tos(source_url, f"{owner_prefix}/videos", f"h3-{task_id}.mp4")
    stored_cover, stored_cover_thumbnail = await archive._video_first_frame(source_url, f"h3-{task_id}", job.user_id)
    request = job.request or {}
    generation_mode = request.get("_h3Mode")
    if not generation_mode:
        generation_mode = "reference" if request.get("image_urls") or request.get("video_urls") or request.get("audio_urls") else "text"
    return {
        "provider": "runninghub",
        "providerTaskId": task_id,
        "model": request.get("model") or "minimax-h3-runninghub",
        "usage": data.get("usage") or {},
        "videoUrl": stored_url,
        "coverUrl": stored_cover,
        "coverThumbnailUrl": stored_cover_thumbnail,
        "sourceUrl": source_url,
        "duration": request.get("duration"),
        "ratio": request.get("ratio"),
        "generationMode": generation_mode,
        "promptCompiler": request.get("_promptCompiler"),
        "promptCompilerVersion": request.get("_promptCompilerVersion"),
    }
