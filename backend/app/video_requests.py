"""Shared validation and reproducible submission snapshots for video jobs."""

from fastapi import HTTPException
from pydantic import BaseModel

from .config import settings
from .h3_prompt_compiler import detect_h3_mode, reference_bindings
from .models import AiModelModel, AiProviderModel
from .schemas import VideoGenerationCreate


def generation_request_snapshot(payload: BaseModel, model: AiModelModel, provider: AiProviderModel) -> dict:
    capabilities = dict(model.capabilities or {})
    default_pool = "yinghe-generation" if provider.code == "yinghe" else f"{provider.code}:{model.modality}"
    return {
        **payload.model_dump(mode="json"),
        "_provider": provider.code,
        "_providerModelId": model.provider_model_id,
        "_capabilities": capabilities,
        "_executionPool": capabilities.get("executionPool") or default_pool,
        "_executionConcurrency": capabilities.get("executionConcurrency") or settings.provider_generation_worker_concurrency,
    }


def validate_video_references(payload: VideoGenerationCreate, capabilities: dict) -> None:
    limits = capabilities.get("durations") or {}
    allowed_durations = capabilities.get("durationOptions")
    if allowed_durations and payload.duration not in allowed_durations:
        raise HTTPException(422, f"该视频模型仅支持时长：{allowed_durations}")
    if limits and not limits.get("min", 1) <= payload.duration <= limits.get("max", 30):
        raise HTTPException(422, f"该视频模型时长须在 {limits.get('min')}–{limits.get('max')} 秒之间")
    modes = capabilities.get("referenceModes")
    if modes and payload.h3_mode not in modes:
        raise HTTPException(422, "该视频模型不支持当前参考模式")
    if payload.generate_audio and capabilities.get("audioToggle") is False:
        raise HTTPException(422, "该视频模型不支持背景音开关")
    if payload.watermark and capabilities.get("watermarkToggle") is False:
        raise HTTPException(422, "该视频模型不支持水印开关")
    resolutions = capabilities.get("resolutions")
    if isinstance(resolutions, list) and resolutions and payload.resolution not in resolutions:
        raise HTTPException(422, f"该视频模型不支持 {payload.resolution}，可选：{'、'.join(map(str, resolutions))}")
    reference_resolutions = capabilities.get("referenceResolutions")
    if reference_resolutions and payload.image_urls and payload.h3_mode in {"auto", "reference"} and payload.resolution not in reference_resolutions:
        raise HTTPException(422, "该视频模型的参考图模式仅支持：" + "、".join(reference_resolutions))
    ratios = capabilities.get("ratios")
    if isinstance(ratios, list) and ratios and payload.ratio not in ratios:
        raise HTTPException(422, f"该视频模型不支持画幅 {payload.ratio}")
    for field, capability_key, label in (
        (payload.image_urls, "referenceImage", "图片"),
        (payload.video_urls, "referenceVideo", "视频"),
        (payload.audio_urls, "referenceAudio", "音频"),
    ):
        rule = capabilities.get(capability_key)
        if not isinstance(rule, dict):
            continue
        minimum, maximum = int(rule.get("min") or 0), int(rule.get("max") or 0)
        if len(field) < minimum:
            raise HTTPException(422, f"该视频模型至少需要 {minimum} 个参考{label}")
        if len(field) > maximum:
            supported = "暂不支持" if maximum == 0 else f"最多支持 {maximum} 个"
            raise HTTPException(422, f"该视频模型{supported}参考{label}")
    total_maximum = int(capabilities.get("referenceTotalMax") or 0)
    total = len(payload.image_urls) + len(payload.video_urls) + len(payload.audio_urls)
    if total_maximum and total > total_maximum:
        raise HTTPException(422, f"该视频模型所有参考文件合计最多支持 {total_maximum} 个")
    if capabilities.get("referenceAudioRequiresVisual") and payload.audio_urls and not (payload.image_urls or payload.video_urls):
        raise HTTPException(422, "该视频模型的参考音频不能单独使用，必须同时提供图片或视频")


def validate_h3_mode_inputs(payload: VideoGenerationCreate) -> None:
    """H3 产品模式约束；尾帧模式当前明确不开放。"""
    mode = payload.h3_mode
    images, videos, audios = payload.image_urls, payload.video_urls, payload.audio_urls
    if mode == "text" and (images or videos or audios):
        raise HTTPException(422, "H3 纯文本模式不能提供参考素材")
    if mode == "first_frame" and (len(images) != 1 or videos or audios):
        raise HTTPException(422, "H3 首帧模式必须且只能提供 1 张首帧图片")
    if mode == "first_last" and (len(images) != 2 or videos or audios):
        raise HTTPException(422, "H3 首尾帧模式必须且只能提供首帧、尾帧两张图片")
    if mode == "reference":
        if len(images) > 6 or len(videos) > 1 or len(audios) > 3:
            raise HTTPException(422, "H3 多参考模式最多支持 6 张图片、1 段视频和 3 段音频")
        if audios and not (images or videos):
            raise HTTPException(422, "H3 多参考音频不能单独使用，必须同时提供图片或视频")
        if not (images or videos):
            raise HTTPException(422, "H3 多参考模式至少需要 1 张图片或 1 段视频")


def compile_video_snapshot(
    payload,
    model,
    provider,
    *,
    original_input,
    submission_input,
    identity_indices,
    general_character_fallback=False,
):
    is_h3 = bool((model.capabilities or {}).get("h3Modes"))
    snapshot = generation_request_snapshot(payload, model, provider)
    snapshot["_originalSubmissionInput"] = original_input
    snapshot["_submissionInput"] = submission_input
    snapshot["_identityReferenceIndices"] = sorted(identity_indices)
    if general_character_fallback:
        snapshot["_generalCharacterTextFallback"] = True
    if is_h3:
        snapshot.update(
            {
                "_h3Mode": detect_h3_mode(payload),
                "_referenceBindings": reference_bindings(payload),
                "_workflowVersion": (model.capabilities or {}).get("workflowVersion"),
                "_referenceImageCount": len(payload.image_urls),
                "_identityReferenceIndices": sorted(identity_indices),
                "_referenceVideoCount": len(payload.video_urls),
                "_referenceAudioCount": len(payload.audio_urls),
            }
        )
    return snapshot
