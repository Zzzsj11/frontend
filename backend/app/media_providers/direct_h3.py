from __future__ import annotations

from typing import Any

import httpx

from app.jobs import Job, jobs
from app.media_providers import archive, errors, polling, protocols
from app.schemas import VideoGenerationCreate


def _direct_h3_content(request: VideoGenerationCreate, mode: str) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = [{"type": "text", "text": request.prompt}]
    for index, url in enumerate(request.image_urls):
        role = "reference_image"
        if mode == "first_frame":
            role = "first_frame"
        elif mode == "first_last":
            role = "first_frame" if index == 0 else "last_frame"
        content.append({"type": "image_url", "role": role, "image_url": {"url": url}})
    content.extend({"type": "video_url", "role": "reference_video", "video_url": {"url": url}} for url in request.video_urls)
    content.extend({"type": "audio_url", "role": "reference_audio", "audio_url": {"url": url}} for url in request.audio_urls)
    return content


async def _poll_direct_h3(base: str, headers: dict[str, str], job: Job) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=60) as client:

        async def query() -> dict[str, Any]:
            response = await client.get(f"{base}/video/generation/tasks/{job.provider_task_id}", headers=headers)
            errors._raise_for_status(response)
            body = protocols._unwrap(response.json())
            return body.get("task") if isinstance(body.get("task"), dict) else body

        async for task in polling._video_task_updates(job, query, "H3"):
            status = str(task.get("status") or "").lower()
            await jobs.update_progress(job, job.progress + 3)
            if status == "succeeded":
                return task
            if status in {"failed", "cancelled"}:
                reason = task.get("error") or task.get("message") or f"H3 生成任务状态：{status}"
                raise errors.ProviderError(f"H3 生成失败：{reason}")


async def generate_direct_h3_video(request: VideoGenerationCreate, job: Job) -> dict[str, Any]:
    base, headers = protocols._video_config()
    mode = str((job.request or {}).get("_h3Mode") or request.h3_mode)
    if mode == "auto":
        mode = "reference" if request.image_urls or request.video_urls or request.audio_urls else "text"
    job.idempotency_key = f"{job.id}:h3:{mode}"
    headers["Idempotency-Key"] = job.idempotency_key
    resolution_map = ((job.request or {}).get("_capabilities") or {}).get("providerResolutionMap") or {}
    provider_resolution = str(resolution_map.get(request.resolution) or ("2K" if request.resolution == "1080p" else "768P"))
    payload = {
        "model": str((job.request or {}).get("_providerModelId") or "MiniMax-H3"),
        "content": _direct_h3_content(request, mode),
        "resolution": provider_resolution,
        "duration": request.duration,
        "ratio": request.ratio,
        "aigc_watermark": request.watermark,
    }
    await jobs.mark_provider_submitting(job)
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(f"{base}/video/generation/tasks", headers=headers, json=payload)
        errors._raise_for_status(response)
        created = protocols._unwrap(response.json())
    task_id = str(created.get("task_id") or "")
    if not task_id:
        raise errors.ProviderError("H3 提交成功但未返回 task_id")
    await jobs.set_provider_task(job, "yinghe-h3", task_id, idempotency_key=job.idempotency_key)
    return await _store_direct_h3_result(job, await _poll_direct_h3(base, headers, job))


async def _store_direct_h3_result(job: Job, task: dict[str, Any]) -> dict[str, Any]:
    content = task.get("content") if isinstance(task.get("content"), dict) else {}
    source_url = str(content.get("url") or "")
    if not source_url:
        raise errors.ProviderError("H3 生成成功但未返回视频地址")
    task_id = job.provider_task_id or str(task.get("id") or "")
    owner_prefix = f"users/{job.user_id}/generated"
    stored_url = await archive._archive_h3_video_to_tos(source_url, f"{owner_prefix}/videos", f"h3-{task_id}.mp4")
    stored_cover, stored_cover_thumbnail = await archive._video_first_frame(source_url, f"h3-{task_id}", job.user_id)
    request = job.request or {}
    return {
        "provider": "yinghe-h3",
        "providerTaskId": task_id,
        "model": request.get("model") or "minimax-h3",
        "usage": task.get("usage") or {},
        "videoUrl": stored_url,
        "coverUrl": stored_cover,
        "coverThumbnailUrl": stored_cover_thumbnail,
        "sourceUrl": source_url,
        "duration": task.get("duration") or request.get("duration"),
        "ratio": task.get("ratio") or request.get("ratio"),
    }
