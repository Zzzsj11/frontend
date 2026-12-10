"""RunningHub 云端 ComfyUI 工作流客户端（管理后台测试页用）。

接入的是「YZ金鱼-MiniMax H3超级多合一」工作流：一采 ref2va（多图参考生成低清视频+音频），
二采 fl2va（放大后首帧精修出高清成片）。通过 nodeInfoList 动态覆盖节点参数，
节点 ID 映射来自工作流 JSON，正式接入新工作流时需同步更新 NODE_IDS。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx

from .config import settings
from .runninghub_workflows import (
    ASPECT_RATIOS,
    DEFAULT_FIRST_FRAME_MEGAPIXELS,
    DEFAULT_FIRST_LAST_MEGAPIXELS,
    DEFAULT_STAGE1_MEGAPIXELS,
    DEFAULT_STAGE2_MEGAPIXELS,
    DEFAULT_TEXT_MEGAPIXELS,
    FIRST_FRAME_ASPECT_RATIOS,
    FIRST_FRAME_NODE_DURATION,
    FIRST_FRAME_NODE_IMAGE,
    FIRST_FRAME_NODE_PROMPT,
    FIRST_FRAME_NODE_RESOLUTION,
    FIRST_FRAME_NODE_SEED,
    FIRST_FRAME_WORKFLOW_PATH,
    FIRST_LAST_FRAME_WORKFLOW_PATH,
    FIRST_LAST_NODE_DURATION,
    FIRST_LAST_NODE_FIRST_IMAGE,
    FIRST_LAST_NODE_LAST_IMAGE,
    FIRST_LAST_NODE_PROMPT,
    FIRST_LAST_NODE_PROMPT_TEXT,
    FIRST_LAST_NODE_RESOLUTION,
    FIRST_LAST_NODE_SEED,
    MAX_DURATION,
    MAX_REFERENCE_AUDIOS,
    MAX_REFERENCE_FILES,
    MAX_REFERENCE_IMAGES,
    MAX_REFERENCE_VIDEOS,
    MEGAPIXELS_MAX,
    MEGAPIXELS_MIN,
    MEGAPIXELS_PRESETS_16X9,
    MIN_DURATION,
    NODE_DURATION,
    NODE_PROMPT,
    NODE_REF_IMAGES,
    NODE_SEEDS,
    NODE_STAGE1_RESOLUTION,
    NODE_STAGE2_RESOLUTION,
    REFERENCE_AUDIO_SLOTS,
    REFERENCE_IMAGE_PREVIEWS,
    REFERENCE_IMAGE_SLOTS,
    REFERENCE_NODE_DURATION,
    REFERENCE_NODE_MODEL,
    REFERENCE_NODE_PROMPT,
    REFERENCE_NODE_SEEDS,
    REFERENCE_NODE_STAGE1_RESOLUTION,
    REFERENCE_NODE_STAGE2_RESOLUTION,
    REFERENCE_VIDEO_SLOTS,
    REFERENCE_WORKFLOW_PATH,
    TEXT_ASPECT_RATIOS,
    TEXT_NODE_DURATION,
    TEXT_NODE_PROMPT,
    TEXT_NODE_RESOLUTION,
    TEXT_NODE_SEED,
    TEXT_WORKFLOW_PATH,
    VIDEO_COMBINE_CLASS,
    RunningHubError,
    _configure_output_audio,
    build_first_frame_node_info_list,
    build_first_last_frame_node_info_list,
    build_node_info_list,
    build_reference_workflow,
    build_text_node_info_list,
)


def _base_url() -> str:
    if settings.llm_channel == "all-in-one":
        raise RuntimeError("旧渠道已停用，请使用平台模型")
    return settings.runninghub_base_url


def _headers() -> dict[str, str]:
    if not settings.runninghub_api_key:
        raise RunningHubError("RunningHub API Key 未配置，请在 backend/.env 设置 RUNNINGHUB_API_KEY")
    return {"Content-Type": "application/json", "Authorization": f"Bearer {settings.runninghub_api_key}"}


def _upload_headers() -> dict[str, str]:
    # multipart 上传的 Content-Type 必须由 httpx 按 boundary 生成，不能沿用 JSON 头
    return {key: value for key, value in _headers().items() if key.lower() != "content-type"}


async def _post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    url = f"{_base_url()}{path}"
    try:
        async with httpx.AsyncClient(timeout=settings.runninghub_timeout) as client:
            response = await client.post(url, headers=_headers(), json=payload)
    except RunningHubError:
        raise
    except httpx.HTTPError as exc:
        raise RunningHubError(f"RunningHub 请求失败：{exc}") from exc
    if response.status_code == 401:
        raise RunningHubError("RunningHub API Key 校验失败，请检查 RUNNINGHUB_API_KEY")
    if response.status_code != 200:
        raise RunningHubError(f"RunningHub 返回 HTTP {response.status_code}：{response.text[:300]}")
    try:
        return response.json()
    except ValueError as exc:
        raise RunningHubError(f"RunningHub 响应解析失败：{response.text[:300]}") from exc


async def submit_task(
    *,
    prompt: str,
    duration: float,
    aspect_ratio: str,
    images: list[str],
    seed: int | None = None,
    stage1_megapixels: float = DEFAULT_STAGE1_MEGAPIXELS,
    stage2_megapixels: float = DEFAULT_STAGE2_MEGAPIXELS,
) -> dict[str, Any]:
    """提交工作流任务，返回 RunningHub 原始响应（含 taskId）。"""
    node_info = build_node_info_list(
        prompt=prompt,
        duration=duration,
        aspect_ratio=aspect_ratio,
        images=images,
        seed=seed,
        stage1_megapixels=stage1_megapixels,
        stage2_megapixels=stage2_megapixels,
    )
    payload = {"addMetadata": True, "nodeInfoList": node_info, "instanceType": "default", "usePersonalQueue": "false"}
    result = await _post(f"/run/workflow/{settings.runninghub_workflow_id}", payload)
    if not result.get("taskId"):
        raise RunningHubError(f"RunningHub 未返回 taskId：{result}")
    return result


async def submit_reference_task(
    *,
    prompt: str,
    duration: float,
    aspect_ratio: str,
    images: list[str],
    videos: list[str] | None = None,
    audios: list[str] | None = None,
    seed: int | None = None,
    stage1_megapixels: float = DEFAULT_STAGE1_MEGAPIXELS,
    stage2_megapixels: float = DEFAULT_STAGE2_MEGAPIXELS,
    generate_audio: bool = False,
) -> dict[str, Any]:
    workflow = build_reference_workflow(
        prompt=prompt,
        duration=duration,
        aspect_ratio=aspect_ratio,
        images=images,
        videos=videos,
        audios=audios,
        seed=seed,
        stage1_megapixels=stage1_megapixels,
        stage2_megapixels=stage2_megapixels,
        generate_audio=generate_audio,
    )
    return await _submit_custom_workflow_json(workflow, [], "多参考生成")


async def submit_text_task(
    *,
    prompt: str,
    duration: float,
    aspect_ratio: str,
    seed: int | None = None,
    megapixels: float = DEFAULT_TEXT_MEGAPIXELS,
    generate_audio: bool = False,
) -> dict[str, Any]:
    """使用完整 workflow JSON 提交 H3 纯文生视频任务。"""
    node_info = build_text_node_info_list(
        prompt=prompt,
        duration=duration,
        aspect_ratio=aspect_ratio,
        seed=seed,
        megapixels=megapixels,
    )
    return await _submit_custom_workflow(TEXT_WORKFLOW_PATH, node_info, "纯文生视频", generate_audio=generate_audio)


async def submit_first_frame_task(
    *,
    prompt: str,
    duration: float,
    aspect_ratio: str,
    image: str,
    seed: int | None = None,
    megapixels: float = DEFAULT_FIRST_FRAME_MEGAPIXELS,
    generate_audio: bool = False,
) -> dict[str, Any]:
    """使用完整 workflow JSON 提交 H3 首帧生视频任务。"""
    node_info = build_first_frame_node_info_list(
        prompt=prompt,
        duration=duration,
        aspect_ratio=aspect_ratio,
        image=image,
        seed=seed,
        megapixels=megapixels,
    )
    return await _submit_custom_workflow(FIRST_FRAME_WORKFLOW_PATH, node_info, "首帧生视频", generate_audio=generate_audio)


async def submit_first_last_frame_task(
    *,
    prompt: str,
    duration: float,
    aspect_ratio: str,
    first_image: str,
    last_image: str,
    seed: int | None = None,
    megapixels: float = DEFAULT_FIRST_LAST_MEGAPIXELS,
    generate_audio: bool = False,
) -> dict[str, Any]:
    """使用官方 FL2VA 工作流提交首尾帧生视频任务。"""
    node_info = build_first_last_frame_node_info_list(
        prompt=prompt,
        duration=duration,
        aspect_ratio=aspect_ratio,
        first_image=first_image,
        last_image=last_image,
        seed=seed,
        megapixels=megapixels,
    )
    return await _submit_custom_workflow(FIRST_LAST_FRAME_WORKFLOW_PATH, node_info, "首尾帧生视频", generate_audio=generate_audio)


async def _submit_custom_workflow(
    workflow_path: Path,
    node_info: list[dict[str, Any]],
    label: str,
    *,
    generate_audio: bool = False,
) -> dict[str, Any]:
    """通过高级接口提交随代码版本管理的完整 ComfyUI 工作流。"""
    try:
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RunningHubError(f"H3 {label}工作流读取失败：{exc}") from exc

    _configure_output_audio(workflow, generate_audio)
    return await _submit_custom_workflow_json(workflow, node_info, label)


async def _submit_custom_workflow_json(workflow: str | dict[str, Any], node_info: list[dict[str, Any]], label: str) -> dict[str, Any]:
    if not isinstance(workflow, str):
        workflow = json.dumps(workflow, ensure_ascii=False, separators=(",", ":"))
    # RunningHub 的高级 ComfyUI 接口允许直接提交完整工作流；返回结构为
    # {code, msg, data:{taskId, taskStatus}}，与 /openapi/v2/run/workflow 不同。
    origin = _base_url().removesuffix("/openapi/v2")
    url = f"{origin}/task/openapi/create"
    payload = {
        "apiKey": settings.runninghub_api_key,
        # 高级接口的校验仍要求 workflowId 非空；传入 workflow 时完整 JSON 优先。
        "workflowId": settings.runninghub_workflow_id,
        "workflow": workflow,
        "nodeInfoList": node_info,
        "addMetadata": True,
        "instanceType": "default",
        "usePersonalQueue": False,
    }
    try:
        async with httpx.AsyncClient(timeout=settings.runninghub_timeout) as client:
            response = await client.post(url, headers=_headers(), json=payload)
    except httpx.HTTPError as exc:
        raise RunningHubError(f"RunningHub {label}请求失败：{exc}") from exc
    if response.status_code == 401:
        raise RunningHubError("RunningHub API Key 校验失败，请检查 RUNNINGHUB_API_KEY")
    if response.status_code != 200:
        raise RunningHubError(f"RunningHub {label}返回 HTTP {response.status_code}：{response.text[:300]}")
    try:
        body = response.json()
    except ValueError as exc:
        raise RunningHubError(f"RunningHub {label}响应解析失败：{response.text[:300]}") from exc
    if body.get("code") != 0 or not isinstance(body.get("data"), dict):
        raise RunningHubError(f"RunningHub {label}提交失败：{body.get('msg') or body.get('message') or body}")
    data = body["data"]
    task_id = data.get("taskId")
    if not task_id:
        raise RunningHubError(f"RunningHub {label}未返回 taskId：{data}")
    return {"taskId": str(task_id), "status": data.get("taskStatus", "")}


async def query_task(task_id: str) -> dict[str, Any]:
    """查询任务状态，透传 RunningHub 原始响应。"""
    task_id = task_id.strip()
    if not task_id:
        raise RunningHubError("taskId 不能为空")
    return await _post("/query", {"taskId": task_id})


async def upload_media(content: bytes, filename: str) -> dict[str, Any]:
    """上传参考图，返回 {fileName, downloadUrl, size}；fileName 用于 LoadImage 节点。"""
    if not content:
        raise RunningHubError("上传文件为空")
    safe_name = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] or f"{uuid.uuid4().hex}.png"
    url = f"{_base_url()}/media/upload/binary"
    try:
        async with httpx.AsyncClient(timeout=settings.runninghub_timeout) as client:
            response = await client.post(url, headers=_upload_headers(), files={"file": (safe_name, content)})
    except RunningHubError:
        raise
    except httpx.HTTPError as exc:
        raise RunningHubError(f"RunningHub 上传失败：{exc}") from exc
    if response.status_code != 200:
        raise RunningHubError(f"RunningHub 上传返回 HTTP {response.status_code}：{response.text[:300]}")
    body = response.json()
    if body.get("code") != 0 or not isinstance(body.get("data"), dict):
        raise RunningHubError(f"RunningHub 上传失败：{body.get('message') or body}")
    data = body["data"]
    return {"fileName": data.get("fileName", ""), "downloadUrl": data.get("download_url", ""), "size": data.get("size", "")}


__all__ = [
    "ASPECT_RATIOS",
    "DEFAULT_FIRST_FRAME_MEGAPIXELS",
    "DEFAULT_FIRST_LAST_MEGAPIXELS",
    "DEFAULT_STAGE1_MEGAPIXELS",
    "DEFAULT_STAGE2_MEGAPIXELS",
    "DEFAULT_TEXT_MEGAPIXELS",
    "FIRST_FRAME_ASPECT_RATIOS",
    "FIRST_FRAME_NODE_DURATION",
    "FIRST_FRAME_NODE_IMAGE",
    "FIRST_FRAME_NODE_PROMPT",
    "FIRST_FRAME_NODE_RESOLUTION",
    "FIRST_FRAME_NODE_SEED",
    "FIRST_FRAME_WORKFLOW_PATH",
    "FIRST_LAST_FRAME_WORKFLOW_PATH",
    "FIRST_LAST_NODE_DURATION",
    "FIRST_LAST_NODE_FIRST_IMAGE",
    "FIRST_LAST_NODE_LAST_IMAGE",
    "FIRST_LAST_NODE_PROMPT",
    "FIRST_LAST_NODE_PROMPT_TEXT",
    "FIRST_LAST_NODE_RESOLUTION",
    "FIRST_LAST_NODE_SEED",
    "MAX_DURATION",
    "MAX_REFERENCE_AUDIOS",
    "MAX_REFERENCE_FILES",
    "MAX_REFERENCE_IMAGES",
    "MAX_REFERENCE_VIDEOS",
    "MEGAPIXELS_MAX",
    "MEGAPIXELS_MIN",
    "MEGAPIXELS_PRESETS_16X9",
    "MIN_DURATION",
    "NODE_DURATION",
    "NODE_PROMPT",
    "NODE_REF_IMAGES",
    "NODE_SEEDS",
    "NODE_STAGE1_RESOLUTION",
    "NODE_STAGE2_RESOLUTION",
    "REFERENCE_AUDIO_SLOTS",
    "REFERENCE_IMAGE_PREVIEWS",
    "REFERENCE_IMAGE_SLOTS",
    "REFERENCE_NODE_DURATION",
    "REFERENCE_NODE_MODEL",
    "REFERENCE_NODE_PROMPT",
    "REFERENCE_NODE_SEEDS",
    "REFERENCE_NODE_STAGE1_RESOLUTION",
    "REFERENCE_NODE_STAGE2_RESOLUTION",
    "REFERENCE_VIDEO_SLOTS",
    "REFERENCE_WORKFLOW_PATH",
    "RunningHubError",
    "TEXT_ASPECT_RATIOS",
    "TEXT_NODE_DURATION",
    "TEXT_NODE_PROMPT",
    "TEXT_NODE_RESOLUTION",
    "TEXT_NODE_SEED",
    "TEXT_WORKFLOW_PATH",
    "VIDEO_COMBINE_CLASS",
    "build_first_frame_node_info_list",
    "build_first_last_frame_node_info_list",
    "build_node_info_list",
    "build_reference_workflow",
    "build_text_node_info_list",
    "query_task",
    "submit_first_frame_task",
    "submit_first_last_frame_task",
    "submit_reference_task",
    "submit_task",
    "submit_text_task",
    "upload_media",
]
