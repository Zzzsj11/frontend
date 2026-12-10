from __future__ import annotations

from typing import Any

import httpx

from app import storage
from app.jobs import Job, jobs
from app.media_providers import archive, errors, polling, protocols
from app.schemas import VideoGenerationCreate


def _wan_media(request: VideoGenerationCreate) -> list[dict[str, str]]:
    images = [url.strip() for url in request.image_urls if url.strip()]
    videos = [url.strip() for url in request.video_urls if url.strip()]
    audios = [url.strip() for url in request.audio_urls if url.strip()]
    if request.h3_mode == "first_frame":
        return [{"type": "first_frame", "url": images[0]}] if images else []
    if request.h3_mode == "first_last":
        return [{"type": "first_frame" if index == 0 else "last_frame", "url": url} for index, url in enumerate(images[:2])]
    return [
        *({"type": "reference_image", "url": url} for url in images),
        *({"type": "reference_video", "url": url} for url in videos),
        *({"type": "reference_audio", "url": url} for url in audios),
    ]


async def _query_wan_task(base: str, headers: dict[str, str], task_id: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.get(f"{base}/video/generation/tasks/{task_id}", headers=headers)
        errors._raise_for_status(response)
        return protocols._unwrap(response.json())


async def _poll_wan(base: str, headers: dict[str, str], job: Job) -> dict[str, Any]:
    return await polling._poll_scheduled(
        f"{base}/video/generation/tasks/{job.provider_task_id}",
        headers,
        job,
        timeout_seconds=polling._remaining_video_job_timeout(job),
        timeout_error="视频生成超过20分钟，已判定失败，请重新生成",
    )


async def _store_wan_result(job: Job, task: dict[str, Any]) -> dict[str, Any]:
    source_url = str(task.get("resultUrl") or "")
    if not source_url:
        raise errors.ProviderError("Wan 生成成功但未返回视频地址")
    task_id = job.provider_task_id or str(task.get("taskId") or "")
    owner_prefix = f"users/{job.user_id}/generated"
    stored_url = await storage.import_remote(source_url, f"{owner_prefix}/videos", f"wan-{task_id}.mp4")
    thumbnail_url = str(task.get("thumbnailUrl") or "")
    stored_cover, stored_cover_thumbnail = (
        await storage.import_remote_image(thumbnail_url, f"{owner_prefix}/covers") if thumbnail_url else await archive._video_first_frame(source_url, f"wan-{task_id}", job.user_id)
    )
    request = job.request or {}
    usage = dict(task.get("tokenUsage") or {})
    usage["output_seconds"] = request.get("duration") or 0
    return {
        "provider": "yinghe",
        "providerTaskId": task_id,
        "model": request.get("model") or "wan3.0-video",
        "usage": usage,
        "videoUrl": stored_url,
        "coverUrl": stored_cover,
        "coverThumbnailUrl": stored_cover_thumbnail,
        "sourceUrl": source_url,
        "duration": request.get("duration"),
        "ratio": request.get("ratio"),
    }


async def generate_wan_video(request: VideoGenerationCreate, job: Job) -> dict[str, Any]:
    base, headers = protocols._video_config()
    job.idempotency_key = f"{job.id}:wan-native"
    headers["Idempotency-Key"] = job.idempotency_key
    resolution_map = ((job.request or {}).get("_capabilities") or {}).get("providerResolutionMap") or {}
    media = _wan_media(request)
    input_data: dict[str, Any] = {"prompt": request.prompt}
    if media:
        input_data["media"] = media
    payload = {
        "model": str((job.request or {}).get("_providerModelId") or request.model or "wan3.0-video"),
        "input": input_data,
        "parameters": {
            "resolution": str(resolution_map.get(request.resolution) or request.resolution.upper()),
            "ratio": request.ratio,
            "duration": request.duration,
            "audio": request.generate_audio,
            "watermark": request.watermark,
        },
    }
    await jobs.mark_provider_submitting(job)
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(f"{base}/video/generation/tasks", headers=headers, json=payload)
        errors._raise_for_status(response)
        created = protocols._unwrap(response.json())
    task_id = str(created.get("taskId") or "")
    if not task_id:
        raise errors.ProviderError("Wan 提交成功但未返回 taskId")
    await jobs.set_provider_task(job, "yinghe-wan", task_id, idempotency_key=job.idempotency_key)
    return await _store_wan_result(job, await _poll_wan(base, headers, job))
