from __future__ import annotations

from typing import Any

import httpx

from app import storage
from app.jobs import Job, jobs
from app.media_providers import archive, errors, polling, protocols, wan
from app.schemas import VideoGenerationCreate


async def _query_happyhorse_task(base: str, headers: dict[str, str], task_id: str) -> dict[str, Any]:
    return await wan._query_wan_task(base, headers, task_id)


async def _poll_happyhorse(base: str, headers: dict[str, str], job: Job) -> dict[str, Any]:
    return await polling._poll_scheduled(
        f"{base}/video/generation/tasks/{job.provider_task_id}",
        headers,
        job,
        timeout_seconds=polling._remaining_video_job_timeout(job),
        timeout_error="HappyHorse 视频生成超过20分钟，已判定失败，请重新生成",
    )


async def _store_happyhorse_result(job: Job, task: dict[str, Any]) -> dict[str, Any]:
    source_url = str(task.get("resultUrl") or "")
    if not source_url:
        raise errors.ProviderError("HappyHorse 生成成功但未返回视频地址")
    task_id = job.provider_task_id or str(task.get("taskId") or "")
    owner_prefix = f"users/{job.user_id}/generated"
    stored_url = await storage.import_remote(source_url, f"{owner_prefix}/videos", f"happyhorse-{task_id}.mp4")
    thumbnail_url = str(task.get("thumbnailUrl") or "")
    stored_cover, stored_cover_thumbnail = (
        await storage.import_remote_image(thumbnail_url, f"{owner_prefix}/covers")
        if thumbnail_url
        else await archive._video_first_frame(source_url, f"happyhorse-{task_id}", job.user_id)
    )
    request = job.request or {}
    usage = dict(task.get("tokenUsage") or {})
    return {
        "provider": "yinghe",
        "providerTaskId": task_id,
        "model": request.get("model") or request.get("_providerModelId") or "happyhorse-1.1-t2v",
        "usage": usage,
        "videoUrl": stored_url,
        "coverUrl": stored_cover,
        "coverThumbnailUrl": stored_cover_thumbnail,
        "sourceUrl": source_url,
        "duration": request.get("duration"),
        "ratio": request.get("ratio"),
        "generationMode": str(request.get("_providerModelId") or "").rsplit("-", 1)[-1],
    }


async def generate_happyhorse_video(request: VideoGenerationCreate, job: Job) -> dict[str, Any]:
    base, headers = protocols._video_config()
    model = str((job.request or {}).get("_providerModelId") or request.model or "")
    images = [url.strip() for url in request.image_urls if url.strip()]
    input_data: dict[str, Any] = {"prompt": request.prompt}
    if model.endswith("-t2v"):
        if images:
            raise errors.ProviderRejectedError("HappyHorse 文生视频不支持参考图片")
    elif model.endswith("-i2v"):
        if len(images) != 1:
            raise errors.ProviderRejectedError("HappyHorse 图生视频必须且只能提供 1 张首帧图片")
        input_data["media"] = [{"type": "first_frame", "url": images[0]}]
    elif model.endswith("-r2v"):
        if not 1 <= len(images) <= 9:
            raise errors.ProviderRejectedError("HappyHorse 参考生视频必须提供 1–9 张参考图片")
        input_data["media"] = [{"type": "reference_image", "url": url} for url in images]
    else:
        raise errors.ProviderRejectedError(f"不支持的 HappyHorse 模型：{model}")

    resolution_map = ((job.request or {}).get("_capabilities") or {}).get("providerResolutionMap") or {}
    parameters: dict[str, Any] = {
        "resolution": str(resolution_map.get(request.resolution) or request.resolution.upper()),
        "duration": int(request.duration),
        "watermark": request.watermark,
    }
    # 首帧图生的画幅由输入图片决定，供应商明确不接受 ratio。
    if not model.endswith("-i2v"):
        parameters["ratio"] = request.ratio
    payload = {"model": model, "input": input_data, "parameters": parameters}
    job.idempotency_key = f"{job.id}:happyhorse:{model.rsplit('-', 1)[-1]}"
    headers.update({"Idempotency-Key": job.idempotency_key, "X-DashScope-Async": "enable"})
    await jobs.mark_provider_submitting(job)
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(f"{base}/video/generation/tasks", headers=headers, json=payload)
        errors._raise_for_status(response)
        created = protocols._unwrap(response.json())
    task_id = str(created.get("taskId") or "")
    if not task_id:
        raise errors.ProviderError("HappyHorse 提交成功但未返回 taskId")
    await jobs.set_provider_task(job, "yinghe-happyhorse", task_id, idempotency_key=job.idempotency_key)
    return await _store_happyhorse_result(job, await _poll_happyhorse(base, headers, job))
