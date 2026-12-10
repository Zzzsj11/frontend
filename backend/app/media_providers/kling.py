from __future__ import annotations

from typing import Any

import httpx

from app import storage
from app.jobs import Job, jobs
from app.media_providers import archive, errors, polling, protocols
from app.schemas import VideoGenerationCreate


def _unwrap_kling(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise errors.ProviderRejectedError("Kling 返回了无法解析的响应")
    if body.get("code") != 0 or not isinstance(body.get("data"), dict):
        message = str(body.get("message") or body.get("msg") or "Kling 返回错误")
        request_id = str(body.get("request_id") or "")
        suffix = f"（请求ID：{request_id}）" if request_id else ""
        raise errors.ProviderRejectedError(f"{errors.translate_provider_error(message)}{suffix}；供应商响应：{errors._provider_error_body(body)}")
    return body["data"]


async def _query_kling_task(base: str, headers: dict[str, str], task_id: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.get(f"{base}/video/generation/tasks/{task_id}", headers=headers)
        errors._raise_for_status(response)
        return _unwrap_kling(response.json())


async def _poll_kling(base: str, headers: dict[str, str], job: Job) -> dict[str, Any]:
    async for task in polling._video_task_updates(job, lambda: _query_kling_task(base, headers, job.provider_task_id or ""), "Kling"):
        status = str(task.get("task_status") or task.get("status") or "").lower()
        await jobs.update_progress(job, job.progress + 3)
        if status in {"succeed", "succeeded", "success"}:
            return task
        if status in {"failed", "fail", "cancelled", "canceled"}:
            reason = task.get("task_status_msg") or task.get("message") or f"Kling 生成任务状态：{status}"
            raise errors.ProviderError(f"Kling 生成失败：{reason}")


async def _store_kling_result(job: Job, task: dict[str, Any]) -> dict[str, Any]:
    task_result = task.get("task_result") if isinstance(task.get("task_result"), dict) else {}
    videos = task_result.get("videos") if isinstance(task_result.get("videos"), list) else []
    output = next((item for item in videos if isinstance(item, dict) and item.get("url")), None)
    if not output:
        raise errors.ProviderError("Kling 生成成功但未返回视频地址")
    task_id = job.provider_task_id or str(task.get("task_id") or "")
    source_url = str(output["url"])
    owner_prefix = f"users/{job.user_id}/generated"
    stored_url = await storage.import_remote(source_url, f"{owner_prefix}/videos", f"kling-{task_id}.mp4")
    stored_cover, stored_cover_thumbnail = await archive._video_first_frame(source_url, f"kling-{task_id}", job.user_id)
    request = job.request or {}
    return {
        "provider": "yinghe",
        "providerTaskId": task_id,
        "model": request.get("model") or "kling-v3",
        "usage": task.get("usage") or {},
        "videoUrl": stored_url,
        "coverUrl": stored_cover,
        "coverThumbnailUrl": stored_cover_thumbnail,
        "sourceUrl": source_url,
        "duration": output.get("duration") or request.get("duration"),
        "ratio": request.get("ratio"),
    }


def kling_image_inputs(request: VideoGenerationCreate, *, identity_reference: bool = False) -> dict[str, str]:
    images = [url.strip() for url in request.image_urls if url.strip()]
    if not images:
        return {}
    if request.h3_mode == "reference" or (identity_reference and request.h3_mode == "auto"):
        raise errors.ProviderError("Kling 人物参考需要主体 element_list；当前渠道尚未配置主体创建协议，不能将人物参考卡当作视频首帧。请先补齐渠道主体接口。")
    if len(images) > 2 or (len(images) == 2 and request.h3_mode != "first_last"):
        raise errors.ProviderError("Kling V3 多图参考不能作为首尾帧自动提交；首尾帧生成需明确选择 first_last 模式。")
    if request.h3_mode == "first_last" and len(images) != 2:
        raise errors.ProviderError("Kling 首尾帧生成需要两张图片。")
    return {"image": images[0], **({"image_tail": images[1]} if len(images) == 2 else {})}


async def generate_kling_video(request: VideoGenerationCreate, job: Job) -> dict[str, Any]:
    base, headers = protocols._video_config()
    job.idempotency_key = f"{job.id}:kling-native"
    headers["Idempotency-Key"] = job.idempotency_key
    mode = "pro" if request.resolution == "1080p" else "std"
    image_inputs = kling_image_inputs(request, identity_reference=bool((job.request or {}).get("_identityReferenceIndices")))
    payload: dict[str, Any] = {
        "model_name": str((job.request or {}).get("_providerModelId") or "kling-v3"),
        "prompt": request.prompt,
        "duration": request.duration,
        "mode": mode,
        "aspect_ratio": request.ratio,
        "sound": "on" if request.generate_audio else "off",
        "cfg_scale": 0.5,
    }
    if image_inputs:
        payload.update(image_inputs)
        payload.pop("aspect_ratio")
    await jobs.record_provider_request(job, payload)
    await jobs.mark_provider_submitting(job)
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(f"{base}/video/generation/tasks", headers=headers, json=payload)
        errors._raise_for_status(response)
        created = _unwrap_kling(response.json())
    task_id = str(created.get("task_id") or "")
    if not task_id:
        raise errors.ProviderError("Kling 提交成功但未返回 task_id")
    await jobs.set_provider_task(job, "yinghe-kling", task_id, idempotency_key=job.idempotency_key)
    return await _store_kling_result(job, await _poll_kling(base, headers, job))
