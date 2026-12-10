from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx

from app import storage
from app.jobs import Job, jobs
from app.media_providers import archive, errors, polling, protocols
from app.schemas import VideoGenerationCreate


async def _query_toapis_video_task(base: str, headers: dict[str, str], task_id: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.get(f"{base}/v1/videos/generations/{task_id}", headers=headers)
        errors._raise_for_status(response)
        body = response.json()
    if not isinstance(body, dict):
        raise errors.ProviderError("ToAPIs 返回了无法解析的任务状态")
    return body


async def _poll_toapis_video(base: str, headers: dict[str, str], job: Job) -> dict[str, Any]:
    async for task in polling._video_task_updates(job, lambda: _query_toapis_video_task(base, headers, job.provider_task_id or ""), "ToAPIs"):
        status = str(task.get("status") or "").lower()
        await jobs.update_progress(job, int(task.get("progress") or job.progress + 3))
        if status == "completed":
            # ToAPIs 的成片与费用结算可能相差数秒；短暂补查，确保对账保留已确认费用。
            for _ in range(3):
                billing = task.get("billing") if isinstance(task.get("billing"), dict) else {}
                if billing.get("status") in {"settled", "refunded"}:
                    break
                await asyncio.sleep(2)
                task = await _query_toapis_video_task(base, headers, job.provider_task_id or "")
            return task
        if status == "failed":
            error = task.get("error") if isinstance(task.get("error"), dict) else {}
            reason = error.get("message") or task.get("message") or "供应商未返回失败原因"
            model = str((job.request or {}).get("model") or "ToAPIs 视频")
            raise errors.ProviderError(f"{model} 生成失败：{errors.translate_provider_error(str(reason))}；供应商响应：{errors._provider_error_body(task)}")


async def _store_toapis_video_result(job: Job, task: dict[str, Any]) -> dict[str, Any]:
    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    data = result.get("data") if isinstance(result.get("data"), list) else []
    output = next((item for item in data if isinstance(item, dict) and item.get("url")), None)
    if not output:
        model = str((job.request or {}).get("model") or "ToAPIs 视频")
        raise errors.ProviderError(f"{model} 生成成功但未返回视频地址")
    task_id = job.provider_task_id or str(task.get("id") or "")
    source_url = str(output["url"])
    owner_prefix = f"users/{job.user_id}/generated"
    request = job.request or {}
    model = str(request.get("model") or "toapis-video")
    safe_model = re.sub(r"[^a-zA-Z0-9._-]+", "-", model)
    stored_url = await storage.import_remote(source_url, f"{owner_prefix}/videos", f"{safe_model}-{task_id}.mp4")
    stored_cover, stored_cover_thumbnail = await archive._video_first_frame(source_url, f"{safe_model}-{task_id}", job.user_id)
    billing = task.get("billing") if isinstance(task.get("billing"), dict) else {}
    usage = dict(task.get("usage") or {})
    usage.setdefault("output_seconds", request.get("duration") or 0)
    if billing:
        usage["billing"] = billing
    return {
        "provider": "toapis",
        "providerTaskId": task_id,
        "model": request.get("model") or "grok-video-1.5",
        "usage": usage,
        "billing": billing,
        "videoUrl": stored_url,
        "coverUrl": stored_cover,
        "coverThumbnailUrl": stored_cover_thumbnail,
        "sourceUrl": source_url,
        "duration": request.get("duration"),
        "ratio": request.get("ratio"),
    }


async def generate_toapis_grok_video(request: VideoGenerationCreate, job: Job) -> dict[str, Any]:
    base, headers = protocols._toapis_config()
    images = [url.strip() for url in request.image_urls if url.strip()]
    mode = "text_to_video" if not images else "first_frame_image_to_video" if len(images) == 1 else "reference_images_to_video"
    job.idempotency_key = f"{job.id}:grok-video-1.5:{mode}"
    headers["Idempotency-Key"] = job.idempotency_key
    payload: dict[str, Any] = {
        "model": "grok-video-1.5",
        "prompt": request.prompt,
        "video_generation_mode": mode,
        "duration": request.duration,
        "resolution": request.resolution,
        "aspect_ratio": request.ratio,
        "client_business_id": job.id,
    }
    if len(images) == 1:
        payload["image"] = images[0]
    elif images:
        payload["reference_images"] = images
    await jobs.mark_provider_submitting(job)
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(f"{base}/v1/videos/generations", headers=headers, json=payload)
        errors._raise_for_status(response)
        created = response.json()
    task_id = str(created.get("id") or "") if isinstance(created, dict) else ""
    if not task_id:
        raise errors.ProviderError(f"Grok Video 1.5 提交成功但未返回任务 ID；供应商响应：{errors._provider_error_body(created)}")
    await jobs.set_provider_task(job, "toapis-grok", task_id, idempotency_key=job.idempotency_key)
    return await _store_toapis_video_result(job, await _poll_toapis_video(base, headers, job))


async def generate_toapis_viduq3_video(request: VideoGenerationCreate, job: Job) -> dict[str, Any]:
    base, headers = protocols._toapis_config()
    model = str((job.request or {}).get("_providerModelId") or request.model)
    if model not in {"viduq3-pro", "viduq3-turbo", "viduq3"}:
        raise errors.ProviderError(f"不支持的 Vidu Q3 模型：{model}")
    images = [url.strip() for url in request.image_urls if url.strip()]
    max_images = 7 if model == "viduq3" else 2
    if model == "viduq3" and not images:
        raise errors.ProviderError("Vidu Q3 参考生视频至少需要 1 张参考图")
    if len(images) > max_images:
        raise errors.ProviderError(f"{model} 最多支持 {max_images} 张参考图")
    if model == "viduq3" and request.resolution == "540p":
        raise errors.ProviderError("Vidu Q3 参考生视频仅支持 720p 或 1080p")
    job.idempotency_key = f"{job.id}:viduq3:{model}"
    headers["Idempotency-Key"] = job.idempotency_key
    payload: dict[str, Any] = {
        "model": model,
        "prompt": request.prompt,
        "duration": request.duration,
        "resolution": request.resolution,
        "audio": request.generate_audio,
        "client_business_id": job.id,
    }
    if images:
        payload["image_urls"] = images
    else:
        payload["aspect_ratio"] = request.ratio
    await jobs.mark_provider_submitting(job)
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(f"{base}/v1/videos/generations", headers=headers, json=payload)
        errors._raise_for_status(response)
        created = response.json()
    task_id = str(created.get("id") or created.get("task_id") or "") if isinstance(created, dict) else ""
    if not task_id:
        raise errors.ProviderError(f"{model} 提交成功但未返回任务 ID；供应商响应：{errors._provider_error_body(created)}")
    await jobs.set_provider_task(job, "toapis-viduq3", task_id, idempotency_key=job.idempotency_key)
    return await _store_toapis_video_result(job, await _poll_toapis_video(base, headers, job))
