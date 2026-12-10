from __future__ import annotations

import re
from typing import Any

import httpx

from app import config as app_config
from app.jobs import Job, jobs
from app.media_providers import direct_h3, errors, happyhorse, images, kling, polling, protocols, runninghub_h3, seedance, toapis, wan, yseeai
from app.schemas import ImageGenerationCreate, VideoGenerationCreate


async def list_video_models(*, user_id: str | None = None) -> list[dict[str, Any]]:
    """查询 all in one 当前 Key 可见的视频模型，不暴露历史供应商目录。"""
    from app.all_in_one import headers

    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.get(app_config.settings.all_in_one_base_url + "/v1/models", headers=headers(user_id=user_id))
        errors._raise_for_status(response)
        body = response.json()
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise errors.ProviderError("模型列表接口未返回 data 数组")
    return [item for item in body["data"] if isinstance(item, dict) and item.get("kind") == "video"]


async def generate_image(request: ImageGenerationCreate, job: Job) -> dict[str, Any]:
    protocols.validate_media_job_source(job)
    if (job.request or {}).get("_provider") == "all-in-one":
        from app.all_in_one import generate

        request = ImageGenerationCreate.model_validate({key: value for key, value in (job.request or {}).items() if not key.startswith("_")})
        return await generate(request, job)
    if (job.request or {}).get("_provider") == "toapis":
        return await images._generate_toapis_image(request, job)
    base, headers = protocols._image_config()
    # 供应商以 Header 中的 Idempotency-Key 去重创建。键必须在发请求前由
    # 本地持久化工单 ID 确定，不能使用 _headers() 的随机默认值，否则进程
    # 在“供应商已受理、taskId 尚未落库”的窗口恢复时仍可能重复生图。
    job.idempotency_key = f"{job.id}:image"
    headers["Idempotency-Key"] = job.idempotency_key
    payload: dict[str, Any] = {
        "model": request.model or app_config.settings.image_model,
        "prompt": request.prompt,
        "size": request.size,
        "quality": request.quality,
        "n": request.n,
    }
    if request.images:
        payload["image"] = request.images if len(request.images) > 1 else request.images[0]
    await jobs.mark_provider_submitting(job)
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(f"{base}/image/generation/tasks", headers=headers, json=payload)
        errors._raise_for_status(response)
        created = protocols._unwrap(response.json())
        task_id = created.get("taskId")
        if not task_id:
            raise errors.ProviderError("生图接口未返回 taskId")
        await jobs.set_provider_task(job, "yinghe", task_id, idempotency_key=headers.get("Idempotency-Key"))
    data = await polling._poll_scheduled(
        f"{base}/image/generation/tasks/{task_id}",
        headers,
        job,
        timeout_seconds=polling._remaining_provider_timeout(job, polling.IMAGE_POLL_TIMEOUT_SECONDS),
        timeout_error="gpt-image-2 生成超过10分钟，已判定失败",
    )
    return await images._store_image_result(job, task_id, data, created)


async def generate_video(request: VideoGenerationCreate, job: Job) -> dict[str, Any]:
    protocols.validate_media_job_source(job)
    if request.mock and (not app_config.settings.mock_video_enabled or (job.request or {}).get("_provider") != "all-in-one"):
        raise errors.ProviderError("模拟视频仅支持测试环境的 All-in-One 模型")
    if (job.request or {}).get("_provider") == "all-in-one":
        from app.all_in_one import generate

        return await generate(request, job)
    if (job.request or {}).get("_provider") == "runninghub":
        return await runninghub_h3.generate_h3_video(request, job)
    if (job.request or {}).get("_providerModelId") == "MiniMax-H3":
        return await direct_h3.generate_direct_h3_video(request, job)
    if ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "wan-native":
        return await wan.generate_wan_video(request, job)
    if ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "kling-native":
        return await kling.generate_kling_video(request, job)
    if ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "happyhorse-native":
        return await happyhorse.generate_happyhorse_video(request, job)
    if ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "veo-unified":
        return await yseeai.generate_veo_video(request, job)
    if ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "gemini-omni-unified":
        return await yseeai.generate_gemini_omni_video(request, job)
    if ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "grok-toapis":
        return await toapis.generate_toapis_grok_video(request, job)
    if ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "viduq3-toapis":
        return await toapis.generate_toapis_viduq3_video(request, job)
    task_id, created, base, headers = await seedance._submit_seedance_video(request, job, request.image_urls)
    try:
        data = await polling._poll_scheduled(
            f"{base}/v3/video/tasks/{task_id}",
            headers,
            job,
            timeout_seconds=polling._remaining_video_job_timeout(job),
            timeout_error="视频生成超过20分钟，已判定失败，请重新生成",
        )
    except errors.ProviderError as exc:
        message = str(exc)
        allow_fallback = bool((job.request or {}).get("_generalCharacterTextFallback"))
        real_person_blocked = "疑似包含真实人物" in message or bool(re.search(r"may contain real person", message, re.IGNORECASE))
        if not (allow_fallback and request.image_urls and real_person_blocked):
            raise
        # 通用人物镜不要求跨镜身份一致。若 AI 场景首帧被上游误判为
        # 真人参考，安全降级为纯文本视频，避免整条全量任务被阻断。
        task_id, created, base, headers = await seedance._submit_seedance_video(request, job, [])
        data = await polling._poll_scheduled(
            f"{base}/v3/video/tasks/{task_id}",
            headers,
            job,
            timeout_seconds=polling._remaining_video_job_timeout(job),
            timeout_error="视频生成超过20分钟，已判定失败，请重新生成",
        )
        result = await seedance._store_video_result(job, task_id, data, created)
        result["referenceFallback"] = "text-to-video-real-person-policy"
        return result
    return await seedance._store_video_result(job, task_id, data, created)
