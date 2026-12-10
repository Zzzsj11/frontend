from __future__ import annotations

from typing import Any

import httpx

from app import config as app_config
from app import storage
from app.jobs import Job, jobs
from app.media_providers import archive, errors, polling, protocols
from app.schemas import VideoGenerationCreate


async def _submit_seedance_video(request: VideoGenerationCreate, job: Job, image_urls: list[str]) -> tuple[str, dict[str, Any], str, dict[str, str]]:
    base, headers = protocols._video_config()
    # 同一逻辑创建在网络重试时始终使用相同键；文本降级是另一份请求体，必须使用独立键。
    variant = "reference" if image_urls else "text"
    if (job.request or {}).get("_contentSafetyRetry"):
        variant += ":content-safety"
    job.idempotency_key = f"{job.id}:{variant}"
    headers["Idempotency-Key"] = job.idempotency_key
    content: list[dict[str, Any]] = [{"type": "text", "text": request.prompt}]
    content.extend({"type": "image_url", "image_url": {"url": url}, "role": "reference_image"} for url in image_urls)
    resolution_map = ((job.request or {}).get("_capabilities") or {}).get("providerResolutionMap") or {}
    payload = {
        "model": request.model or app_config.settings.video_model,
        "content": content,
        "generate_audio": request.generate_audio,
        "ratio": request.ratio,
        "resolution": str(resolution_map.get(request.resolution) or request.resolution),
        "duration": request.duration,
        "watermark": request.watermark,
        # 让上游返回尾帧图做封面，免去本地 ffmpeg 抽帧
        "return_last_frame": True,
    }
    for field in ((job.request or {}).get("_capabilities") or {}).get("providerOmitFields") or []:
        payload.pop(str(field), None)
    await jobs.mark_provider_submitting(job)
    async with httpx.AsyncClient(timeout=60) as client:
        response = await protocols._post_idempotent_video_create(
            client,
            f"{base}/v3/video/tasks",
            headers=headers,
            payload=payload,
            job=job,
            provider="yinghe",
        )
        errors._raise_for_status(response)
        created = protocols._unwrap(response.json())
        # V3 Seedance 官方报文：任务 ID 字段为 id（旧版为 taskId）
        task_id = created.get("id")
        if not task_id:
            raise errors.ProviderError("视频接口未返回任务 id")
        await jobs.set_provider_task(job, "yinghe", task_id, idempotency_key=headers.get("Idempotency-Key"))
    return task_id, created, base, headers


async def _store_video_result(job: Job, task_id: str, data: dict[str, Any], created: dict[str, Any]) -> dict[str, Any]:
    async with polling._result_semaphore("video"):
        return await _store_video_result_inner(job, task_id, data, created)


async def _store_video_result_inner(job: Job, task_id: str, data: dict[str, Any], created: dict[str, Any]) -> dict[str, Any]:
    request = job.request or {}
    # V3 Seedance 报文：结果在 content.video_url / content.last_frame_url
    content = data.get("content") if isinstance(data.get("content"), dict) else {}
    source_url = content.get("video_url")
    if not source_url:
        raise errors.ProviderError("视频生成成功但未返回地址")
    owner_prefix = f"users/{job.user_id}/generated"
    stored_url = await storage.import_remote(source_url, f"{owner_prefix}/videos", f"{task_id}.mp4")
    cover_url = content.get("last_frame_url")
    stored_cover, stored_cover_thumbnail = (
        await storage.import_remote_image(cover_url, f"{owner_prefix}/covers") if cover_url else await archive._video_first_frame(source_url, task_id, job.user_id)
    )
    return {
        "provider": str(request.get("_provider") or "yinghe"),
        "providerTaskId": task_id,
        "model": request.get("model") or app_config.settings.video_model,
        "usage": protocols._usage(data) or protocols._usage(created),
        "videoUrl": stored_url,
        "coverUrl": stored_cover,
        "coverThumbnailUrl": stored_cover_thumbnail,
        "sourceUrl": source_url,
        "duration": request.get("duration"),
        "ratio": request.get("ratio"),
    }
