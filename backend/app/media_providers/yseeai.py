from __future__ import annotations

import base64
import io
import re
from typing import Any

import httpx
from PIL import Image, UnidentifiedImageError

from app import storage
from app.jobs import Job, jobs
from app.media_providers import archive, errors, polling, protocols
from app.schemas import VideoGenerationCreate


def _unwrap_yseeai_unified(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise errors.ProviderRejectedError("英和海外返回了无法解析的响应")
    code = body.get("code")
    if code not in (None, 0, 200, "0", "200"):
        message = errors._provider_error_message(body) or "英和海外返回错误"
        raise errors.ProviderRejectedError(f"{errors.translate_provider_error(message)}；供应商响应：{errors._provider_error_body(body)}")
    data = body.get("data")
    return data if isinstance(data, dict) else body


async def _query_gemini_omni_task(base: str, headers: dict[str, str], task_id: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.get(f"{base}/video/generation/tasks/{task_id}", headers=headers)
        errors._raise_for_status(response)
        data = _unwrap_yseeai_unified(response.json())
        return data.get("task") if isinstance(data.get("task"), dict) else data


async def _poll_gemini_omni(base: str, headers: dict[str, str], job: Job) -> dict[str, Any]:
    async for task in polling._video_task_updates(job, lambda: _query_gemini_omni_task(base, headers, job.provider_task_id or ""), "英和海外视频"):
        status = str(task.get("status") or task.get("task_status") or task.get("state") or "").lower()
        await jobs.update_progress(job, int(task.get("progress") or job.progress + 3))
        if status in {"succeed", "succeeded", "success", "completed", "done"}:
            return task
        if status in {"failed", "fail", "cancelled", "canceled", "error"}:
            error = task.get("error") if isinstance(task.get("error"), dict) else {}
            reason = task.get("failReason") or task.get("message") or error.get("message") or f"任务状态：{status}"
            raise errors.ProviderError(f"英和海外视频生成失败：{errors.translate_provider_error(str(reason))}")


def _gemini_omni_video_url(task: dict[str, Any]) -> str:
    candidates: list[Any] = [
        task.get("video_url"),
        task.get("videoUrl"),
        task.get("result_url"),
        task.get("resultUrl"),
    ]
    for key in ("content", "result", "output", "task_result"):
        value = task.get(key)
        if isinstance(value, dict):
            candidates.extend((value.get("video_url"), value.get("videoUrl"), value.get("url")))
            videos = value.get("videos")
            if isinstance(videos, list):
                candidates.extend(item.get("url") for item in videos if isinstance(item, dict))
    for key in ("results", "videos", "resultUrls"):
        value = task.get(key)
        if isinstance(value, list):
            candidates.extend(item.get("url") if isinstance(item, dict) else item for item in value)
    return next((str(value) for value in candidates if isinstance(value, str) and value.strip()), "")


async def _store_gemini_omni_result(job: Job, task: dict[str, Any]) -> dict[str, Any]:
    source_url = _gemini_omni_video_url(task)
    if not source_url:
        raise errors.ProviderError("英和海外视频生成成功但未返回视频地址")
    task_id = job.provider_task_id or str(task.get("task_id") or task.get("taskId") or task.get("id") or "")
    owner_prefix = f"users/{job.user_id}/generated"
    model = str((job.request or {}).get("model") or "gemini-omni-flash-preview")
    safe_model = re.sub(r"[^a-zA-Z0-9._-]+", "-", model).strip("-")
    stored_url = await storage.import_remote(source_url, f"{owner_prefix}/videos", f"{safe_model}-{task_id}.mp4")
    stored_cover, stored_cover_thumbnail = await archive._video_first_frame(source_url, f"{safe_model}-{task_id}", job.user_id)
    request = job.request or {}
    usage = dict(task.get("usage") or {})
    usage.setdefault("output_seconds", request.get("duration") or 0)
    return {
        "provider": "yseeai",
        "providerTaskId": task_id,
        "model": model,
        "usage": usage,
        "videoUrl": stored_url,
        "coverUrl": stored_cover,
        "coverThumbnailUrl": stored_cover_thumbnail,
        "sourceUrl": source_url,
        "duration": task.get("duration") or request.get("duration"),
        "ratio": request.get("ratio"),
    }


async def _gemini_omni_image_data_url(url: str) -> str:
    if url.startswith("data:image/"):
        return url
    # Use the shared downloader's public-IP and redirect checks, with a bounded image size.
    _resolved_url, content, _content_type = await storage.download_public_url(url, max_bytes=20 * 1024 * 1024)
    try:
        with Image.open(io.BytesIO(content)) as image:
            mime = Image.MIME.get(image.format or "")
            image.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise errors.ProviderError("Gemini Omni 参考图片无法解析，请检查原图") from exc
    if not mime or not mime.startswith("image/"):
        raise errors.ProviderError("Gemini Omni 参考素材必须是图片")
    return f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"


async def generate_gemini_omni_video(request: VideoGenerationCreate, job: Job) -> dict[str, Any]:
    base, headers = protocols._yseeai_config()
    images = [url.strip() for url in request.image_urls if url.strip()]
    identity_reference = bool((job.request or {}).get("_identityReferenceIndices"))
    task = "text_to_video" if not images else "image_to_video" if len(images) == 1 and not identity_reference else "reference_to_video"
    job.idempotency_key = f"{job.id}:gemini-omni:{task}"
    headers["Idempotency-Key"] = job.idempotency_key
    payload: dict[str, Any] = {
        "model": str((job.request or {}).get("_providerModelId") or "gemini-omni-flash-preview"),
        "prompt": request.prompt,
        "duration": request.duration,
        "metadata": {"aspect_ratio": request.ratio, "task": task},
    }
    if images:
        payload["images"] = [await _gemini_omni_image_data_url(url) for url in images]
    await jobs.record_provider_request(job, payload)
    await jobs.mark_provider_submitting(job)
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(f"{base}/video/generation/tasks", headers=headers, json=payload)
        errors._raise_for_status(response)
        created = _unwrap_yseeai_unified(response.json())
    task_id = str(created.get("task_id") or created.get("taskId") or created.get("id") or created.get("interaction_id") or "")
    if not task_id:
        raise errors.ProviderError("Gemini Omni 提交成功但未返回任务 ID")
    await jobs.set_provider_task(job, "yseeai-omni", task_id, idempotency_key=job.idempotency_key)
    return await _store_gemini_omni_result(job, await _poll_gemini_omni(base, headers, job))


def _veo_size(ratio: str, resolution: str) -> str:
    sizes = {
        ("16:9", "720p"): "1280x720",
        ("9:16", "720p"): "720x1280",
        ("16:9", "1080p"): "1920x1080",
        ("9:16", "1080p"): "1080x1920",
        ("16:9", "4k"): "3840x2160",
        ("9:16", "4k"): "2160x3840",
    }
    return sizes.get((ratio, resolution), sizes[("16:9", "720p")])


async def generate_veo_video(request: VideoGenerationCreate, job: Job) -> dict[str, Any]:
    base, headers = protocols._yseeai_config()
    images = [url.strip() for url in request.image_urls if url.strip()]
    variant = "image" if images else "text"
    job.idempotency_key = f"{job.id}:veo-unified:{variant}"
    headers["Idempotency-Key"] = job.idempotency_key
    payload: dict[str, Any] = {
        "model": str((job.request or {}).get("_providerModelId") or request.model),
        "prompt": request.prompt,
        "duration": request.duration,
        "size": _veo_size(request.ratio, request.resolution),
        "resolution": request.resolution,
        "metadata": {"aspectRatio": request.ratio, "resolution": request.resolution},
    }
    if images:
        payload["images"] = images
    await jobs.mark_provider_submitting(job)
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(f"{base}/video/generation/tasks", headers=headers, json=payload)
        errors._raise_for_status(response)
        created = _unwrap_yseeai_unified(response.json())
    task_id = str(created.get("task_id") or created.get("taskId") or created.get("id") or created.get("interaction_id") or "")
    if not task_id:
        raise errors.ProviderError("Veo 提交成功但未返回任务 ID")
    await jobs.set_provider_task(job, "yseeai-unified", task_id, idempotency_key=job.idempotency_key)
    return await _store_gemini_omni_result(job, await _poll_gemini_omni(base, headers, job))
