from __future__ import annotations

from typing import Any

import httpx

from app import generation_context
from app.jobs import Job, jobs
from app.media_providers import direct_h3, errors, happyhorse, images, kling, polling, protocols, runninghub_h3, seedance, toapis, wan, yseeai
from app.runninghub import RunningHubError
from app.runninghub import query_task as runninghub_query_task


async def resume_generation(job: Job) -> dict[str, Any]:
    """重启恢复：按已落库的供应商 taskId 续跑轮询，不重复提交任务"""
    protocols.validate_media_job_source(job)
    if not job.provider_task_id:
        raise errors.ProviderError("缺少供应商任务ID，无法恢复")
    if job.provider == "all-in-one" or (job.request or {}).get("_provider") == "all-in-one":
        from app.all_in_one import resume

        return await resume(job)
    if job.kind == "image" and (job.provider == "toapis" or (job.request or {}).get("_provider") == "toapis"):
        base, headers = protocols._toapis_config()
        data = await polling._poll_scheduled(
            f"{base}/v1/images/generations/{job.provider_task_id}",
            headers,
            job,
            timeout_seconds=polling._remaining_provider_timeout(job, polling.IMAGE_POLL_TIMEOUT_SECONDS),
            timeout_error="Nano Banana 2.1 图片生成超过10分钟，已判定失败",
        )
        return await images._store_toapis_image_result(job, data)
    if (job.request or {}).get("_provider") == "runninghub":
        return await runninghub_h3._store_h3_video_result(job, await runninghub_h3._poll_runninghub(job))
    if job.provider == "yinghe-h3" or (job.request or {}).get("_providerModelId") == "MiniMax-H3":
        base, headers = protocols._video_config()
        return await direct_h3._store_direct_h3_result(job, await direct_h3._poll_direct_h3(base, headers, job))
    if job.provider == "yinghe-wan" or ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "wan-native":
        base, headers = protocols._video_config()
        return await wan._store_wan_result(job, await wan._poll_wan(base, headers, job))
    if job.provider == "yinghe-kling" or ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "kling-native":
        base, headers = protocols._video_config()
        return await kling._store_kling_result(job, await kling._poll_kling(base, headers, job))
    if job.provider == "yinghe-happyhorse" or ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "happyhorse-native":
        base, headers = protocols._video_config()
        return await happyhorse._store_happyhorse_result(job, await happyhorse._poll_happyhorse(base, headers, job))
    if job.provider in {"yseeai-omni", "yseeai-unified"} or ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") in {"gemini-omni-unified", "veo-unified"}:
        base, headers = protocols._yseeai_config()
        return await yseeai._store_gemini_omni_result(job, await yseeai._poll_gemini_omni(base, headers, job))
    if job.provider in {"toapis-grok", "toapis-viduq3"} or ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") in {"grok-toapis", "viduq3-toapis"}:
        base, headers = protocols._toapis_config()
        return await toapis._store_toapis_video_result(job, await toapis._poll_toapis_video(base, headers, job))
    if job.kind == "image":
        base, headers = protocols._image_config()
        url, timeout = f"{base}/image/generation/tasks/{job.provider_task_id}", polling.IMAGE_POLL_TIMEOUT_SECONDS
        timeout = polling._remaining_provider_timeout(job, timeout)
        timeout_error = "gpt-image-2 生成超过10分钟，已判定失败"
    elif job.kind == "video":
        base, headers = protocols._video_config()
        url, timeout = f"{base}/v3/video/tasks/{job.provider_task_id}", polling._remaining_video_job_timeout(job)
        timeout_error = "视频生成超过20分钟，已判定失败，请重新生成"
    else:
        raise errors.ProviderError(f"不支持恢复的任务类型：{job.kind}")
    data = await polling._poll_scheduled(url, headers, job, timeout_seconds=timeout, timeout_error=timeout_error)
    return await store_provider_result(job, data)


async def query_provider_task(kind: str, task_id: str, provider: str | None = None) -> dict[str, Any]:
    """单次查询供应商任务状态（管理后台对账用）"""
    protocols.validate_media_provider(provider)
    if kind == "image" and provider == "toapis":
        base, headers = protocols._toapis_config()
        async with httpx.AsyncClient(timeout=60) as client:
            return await polling._query_task(client, f"{base}/v1/images/generations/{task_id}", headers)
    if provider == "all-in-one":
        from app.all_in_one import query_task

        return await query_task(kind, task_id, user_id=generation_context.current_owner())
    if provider == "runninghub":
        try:
            return await runninghub_query_task(task_id)
        except RunningHubError as exc:
            raise errors.ProviderError(f"RunningHub 状态查询失败：{exc}") from exc
    if provider == "yinghe-h3":
        base, headers = protocols._video_config()
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.get(f"{base}/video/generation/tasks/{task_id}", headers=headers)
            errors._raise_for_status(response)
            body = protocols._unwrap(response.json())
        return body.get("task") if isinstance(body.get("task"), dict) else body
    if provider == "yinghe-wan":
        base, headers = protocols._video_config()
        return await wan._query_wan_task(base, headers, task_id)
    if provider == "yinghe-kling":
        base, headers = protocols._video_config()
        return await kling._query_kling_task(base, headers, task_id)
    if provider == "yinghe-happyhorse":
        base, headers = protocols._video_config()
        return await happyhorse._query_happyhorse_task(base, headers, task_id)
    if provider in {"yseeai-omni", "yseeai-unified"}:
        base, headers = protocols._yseeai_config()
        return await yseeai._query_gemini_omni_task(base, headers, task_id)
    if provider in {"toapis-grok", "toapis-viduq3"}:
        base, headers = protocols._toapis_config()
        return await toapis._query_toapis_video_task(base, headers, task_id)
    if kind == "image":
        base, headers = protocols._image_config()
        url = f"{base}/image/generation/tasks/{task_id}"
    elif kind == "video":
        base, headers = protocols._video_config()
        url = f"{base}/v3/video/tasks/{task_id}"
    else:
        raise errors.ProviderError(f"不支持的任务类型：{kind}")
    async with httpx.AsyncClient(timeout=60) as client:
        return await polling._query_task(client, url, headers)


async def check_existing_image(job: Job) -> dict[str, Any]:
    """Check a submitted image exactly once, then deliver only confirmed results."""
    protocols.validate_media_job_source(job)
    try:
        data = await query_provider_task("image", job.provider_task_id or "", job.provider)
    except Exception as exc:
        error = errors.ProviderError("平台状态暂不可查，请核查原任务")
        error.requires_reconciliation = True
        raise error from exc
    status = str(data.get("status") or "").upper()
    if status in {"SUCCESS", "SUCCEEDED", "COMPLETED"}:
        await jobs.record_provider_response(job, "terminal", data)
        try:
            return await store_provider_result(job, data)
        except Exception as exc:
            exc.requires_reconciliation = True
            exc.provider, exc.request_id = job.provider, job.provider_task_id
            exc.usage = data.get("usage") or {}
            raise
    if status in {"FAILED", "CANCELLED", "CANCELED"} or "FAIL" in status:
        await jobs.record_provider_response(job, "terminal", data)
        error = errors._task_failure(data, status)
        if job.provider == "all-in-one":
            from app.all_in_one import confirmed_failure

            error.requires_reconciliation = not confirmed_failure(job.provider_task_id, data)
        error.provider, error.request_id = job.provider, job.provider_task_id
        error.usage = data.get("usage") or {}
        raise error
    error = errors.ProviderError("原图片任务尚未返回结果，请稍后查询原任务")
    error.requires_reconciliation = True
    raise error


async def store_provider_result(job: Job, data: dict[str, Any]) -> dict[str, Any]:
    """供应商成功结果下载落库（重启恢复与对账同步共用）"""
    protocols.validate_media_job_source(job)
    if job.kind == "image" and (job.provider == "toapis" or (job.request or {}).get("_provider") == "toapis"):
        return await images._store_toapis_image_result(job, data)
    if job.provider == "all-in-one" or (job.request or {}).get("_provider") == "all-in-one":
        from app.all_in_one import store_result

        return await store_result(job, data)
    if (job.request or {}).get("_provider") == "runninghub":
        return await runninghub_h3._store_h3_video_result(job, data)
    if job.provider == "yinghe-h3" or (job.request or {}).get("_providerModelId") == "MiniMax-H3":
        return await direct_h3._store_direct_h3_result(job, data)
    if job.provider == "yinghe-wan" or ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "wan-native":
        return await wan._store_wan_result(job, data)
    if job.provider == "yinghe-kling" or ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "kling-native":
        return await kling._store_kling_result(job, data)
    if job.provider == "yinghe-happyhorse" or ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") == "happyhorse-native":
        return await happyhorse._store_happyhorse_result(job, data)
    if job.provider in {"yseeai-omni", "yseeai-unified"} or ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") in {"gemini-omni-unified", "veo-unified"}:
        return await yseeai._store_gemini_omni_result(job, data)
    if job.provider in {"toapis-grok", "toapis-viduq3"} or ((job.request or {}).get("_capabilities") or {}).get("providerProtocol") in {"grok-toapis", "viduq3-toapis"}:
        return await toapis._store_toapis_video_result(job, data)
    task_id = job.provider_task_id or ""
    if job.kind == "image":
        return await images._store_image_result(job, task_id, data, {})
    if job.kind == "video":
        return await seedance._store_video_result(job, task_id, data, {})
    raise errors.ProviderError(f"不支持的任务类型：{job.kind}")
