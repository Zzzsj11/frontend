from __future__ import annotations

from typing import Any

import httpx

from app import config as app_config
from app import storage
from app.jobs import Job, jobs
from app.media_providers import errors, polling, protocols
from app.schemas import ImageGenerationCreate


def _toapis_image_ratio(size: str) -> str:
    allowed = {"1:1", "3:2", "2:3", "4:3", "3:4", "16:9", "9:16", "5:4", "4:5", "21:9", "1:4", "4:1", "1:8", "8:1"}
    if size in allowed:
        return size
    try:
        width, height = (int(part) for part in size.lower().split("x", 1))
        if width <= 0 or height <= 0:
            raise ValueError
    except ValueError as exc:
        raise errors.ProviderError("不支持的图片尺寸；请选择有效画幅") from exc
    return min(allowed, key=lambda ratio: abs(width / height - int(ratio.split(":")[0]) / int(ratio.split(":")[1])))


async def _store_toapis_image_result(job: Job, data: dict[str, Any]) -> dict[str, Any]:
    items = (data.get("result") or {}).get("data") or []
    urls = [item.get("url") for item in items if isinstance(item, dict) and item.get("url")]
    if not urls:
        raise errors.ProviderError("ToAPIs 图片任务成功但未返回 result.data[].url")
    async with polling._result_semaphore("image"):
        stored = [await storage.import_remote_image(url, f"users/{job.user_id}/generated/images") for url in urls]
    return {
        "provider": "toapis",
        "providerTaskId": job.provider_task_id,
        "model": (job.request or {}).get("model") or app_config.settings.image_model,
        "urls": [item[0] for item in stored],
        "thumbnailUrls": [item[1] for item in stored],
        "sourceUrls": urls,
        "usage": {**protocols._usage(data), "platformBilling": data.get("billing")},
    }


async def _generate_toapis_image(request: ImageGenerationCreate, job: Job) -> dict[str, Any]:
    if request.n != 1 or len(request.images) > 14:
        raise errors.ProviderError("Nano Banana 2.1 每次仅生成 1 张图片，最多支持 14 张参考图")
    base, headers = protocols._toapis_config()
    endpoint = f"{base}/v1/images/generations"
    job.idempotency_key = f"{job.id}:image"
    headers["Idempotency-Key"] = job.idempotency_key
    payload: dict[str, Any] = {
        "model": (job.request or {}).get("_providerModelId") or "gemini-nano-banana-2.1",
        "prompt": request.prompt,
        "size": _toapis_image_ratio(request.size),
        "n": 1,
        "metadata": {"resolution": request.resolution},
        "client_business_id": job.id,
    }
    if request.images:
        payload["image_urls"] = request.images
    await jobs.mark_provider_submitting(job)
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(endpoint, headers=headers, json=payload)
        errors._raise_for_status(response)
        created = response.json()
    task_id = created.get("id")
    if not task_id:
        raise errors.ProviderError("ToAPIs 生图接口未返回任务 ID")
    await jobs.set_provider_task(job, "toapis", task_id, idempotency_key=job.idempotency_key)
    data = await polling._poll_scheduled(
        f"{endpoint}/{task_id}",
        headers,
        job,
        timeout_seconds=polling._remaining_provider_timeout(job, polling.IMAGE_POLL_TIMEOUT_SECONDS),
        timeout_error="Nano Banana 2.1 图片生成超过10分钟，已判定失败",
    )
    return await _store_toapis_image_result(job, data)


async def _store_image_result(job: Job, task_id: str, data: dict[str, Any], created: dict[str, Any]) -> dict[str, Any]:
    async with polling._result_semaphore("image"):
        return await _store_image_result_inner(job, task_id, data, created)


async def _store_image_result_inner(job: Job, task_id: str, data: dict[str, Any], created: dict[str, Any]) -> dict[str, Any]:
    urls = data.get("resultUrls") or ([data["resultUrl"]] if data.get("resultUrl") else [])
    if not urls:
        raise errors.ProviderError("生图成功但未返回图片地址")
    owner_prefix = f"users/{job.user_id}/generated/images"
    stored_assets = [await storage.import_remote_image(url, owner_prefix) for url in urls]
    return {
        "provider": "yinghe",
        "providerTaskId": task_id,
        "model": (job.request or {}).get("model") or app_config.settings.image_model,
        "urls": [item[0] for item in stored_assets],
        "thumbnailUrls": [item[1] for item in stored_assets],
        "sourceUrls": urls,
        "usage": protocols._usage(data) or protocols._usage(created),
    }
