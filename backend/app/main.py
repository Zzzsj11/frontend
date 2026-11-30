from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import re
import tempfile
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from PIL import UnidentifiedImageError
from pydantic import BaseModel
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from starlette.exceptions import HTTPException as StarletteHTTPException

from .admin import public_router as model_options_router
from .admin import router as admin_router
from .agent_attribution import agent_attribution_middleware, require_generation_attribution
from .ass_storyboard import group_cues, parse_ass
from .auth import (
    CurrentUser,
    LogoutCredentials,
    clear_refresh_cookie,
    hash_password,
    issue_tokens,
    login,
    password_work,
    refresh_cookie_value,
    revoke_all_refresh_tokens,
    revoke_refresh,
    rotate_refresh,
    stream_session_active,
    user_public,
    verify_password,
)
from .balance import ensure_video_batch_balance, query_all_in_one_credits, query_provider_balances
from .chat import chat_manager
from .config import settings, validate_runtime_security
from .creative import router as creative_router
from .database import close_database, database_ok, database_session, init_database
from .domain import owned_line, owned_project, owned_task, project_audio_json, uid, visible_humans
from .domain import router as domain_router
from .error_logging import expire_client_errors, record_api_error, request_payload
from .generation_preferences import router as generation_preferences_router
from .h3_prompt_compiler import compile_h3_prompt
from .image_download import router as image_download_router
from .image_model_policy import validate_image_selection
from .jobs import Job, automatic_reconciliation, jobs, needs_provider_reconciliation, public_phase, unverified_video_failure
from .media_constraints import normalize_video_duration
from .models import (
    AiModelModel,
    AiProviderModel,
    DigitalHumanModel,
    GenerationJobModel,
    ProjectAudioAssetModel,
    ProjectCastModel,
    ProjectModel,
    ProjectTaskModel,
    SongEmotionProfileModel,
    StoryboardLineModel,
    UserModel,
    utcnow,
)
from .mv_export import router as mv_export_router
from .prompts import get_prompt
from .providers import ProviderError, generate_image, generate_video, kling_image_inputs, resume_generation
from .redis_store import close_redis, redis_ok, release_login_attempt, reserve_login_attempt
from .request_logging import RequestLogMiddleware
from .schemas import (
    ChatMessageCreate,
    ChatSessionCreate,
    GenerationObservedRequest,
    GenerationStatusBatchRequest,
    ImageGenerationCreate,
    LoginCreate,
    PasswordChange,
    PortraitPromptParams,
    RemoteImportCreate,
    VideoGenerationBatchCreate,
    VideoGenerationCreate,
)
from .seed import recover_stale_storyboard_generation, seed_system_data
from .storage import MAX_IMAGE_BYTES, get_storage, image_thumbnail, import_remote, is_platform_storage_host, is_user_owned_tos_url, put_image_with_thumbnail, safe_key
from .task_video_model import lock_video_task
from .task_video_model import router as task_video_model_router
from .upload_validation import ALLOWED_UPLOAD_TYPES
from .usage_quota import consume_daily_quota, reserve_video_admission
from .video_prompt_policy import append_shot_quality_requirements, compile_general_random_provider_prompt, compile_identity_safe_video_prompt

logger = logging.getLogger(__name__)

ASS_AUDIO_MAX_BYTES = 100 * 1024 * 1024


async def probe_audio_duration(content: bytes) -> float:
    with tempfile.TemporaryDirectory(prefix="mv-audio-probe-") as directory:
        path = Path(directory) / "audio.mp3"
        path.write_bytes(content)
        process = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-protocol_whitelist",
            "file,pipe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        from .providers import _communicate_bounded

        try:
            stdout, stderr = await _communicate_bounded(process, 30)
        except TimeoutError as exc:
            raise HTTPException(422, "音频解析超时") from exc
        if process.returncode != 0:
            raise HTTPException(422, f"MP3 文件无法解析：{stderr.decode(errors='ignore')[:120]}")
        try:
            duration = round(float(stdout.decode().strip()), 3)
        except ValueError as exc:
            raise HTTPException(422, "MP3 文件缺少有效时长") from exc
        if duration <= 0:
            raise HTTPException(422, "MP3 文件缺少有效时长")
        return duration


def validate_media_upload(file: UploadFile) -> None:
    filename = file.filename or ""
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    content_type = (file.content_type or "").lower().split(";", 1)[0]
    if suffix not in ALLOWED_UPLOAD_TYPES or content_type not in ALLOWED_UPLOAD_TYPES[suffix]:
        raise HTTPException(422, "仅支持常见图片、视频和音频格式，且文件扩展名必须与 MIME 类型一致")


async def stale_generation_reaper() -> None:
    """定期收编 API 进程重启后遗留的僵尸生成状态。"""
    while True:
        await asyncio.sleep(60)
        try:
            await expire_client_errors()
            await recover_stale_storyboard_generation()
            expired = await jobs.expire_overdue_video_jobs()
            if expired:
                logger.warning("视频生成超过20分钟自动判败：%s 个", expired)
        except Exception:
            logger.exception("僵尸生成任务巡检失败")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    validate_runtime_security()
    await init_database()
    await seed_system_data()
    await recover_stale_storyboard_generation()
    await jobs.expire_overdue_video_jobs()
    if settings.job_execution_mode != "worker":
        recovered = await jobs.recover_stale_jobs(resume_generation)
        if recovered["resumed"] or recovered["failed"]:
            logger.info("媒体生成任务恢复：续跑 %s 个，判败 %s 个", recovered["resumed"], recovered["failed"])
    from .custom_storyboard import serve as admit_custom_prompts
    from .video_reconciliation import serve as reconcile_videos

    custom_prompts = asyncio.create_task(admit_custom_prompts())
    reconciler = asyncio.create_task(reconcile_videos())
    reaper = asyncio.create_task(stale_generation_reaper())
    try:
        yield
    finally:
        custom_prompts.cancel()
        reconciler.cancel()
        await asyncio.gather(custom_prompts, reconciler, return_exceptions=True)
        reaper.cancel()
        with suppress(asyncio.CancelledError):
            await reaper
        await close_redis()
        await close_database()


app = FastAPI(title="MV Agent API", version="0.3.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
# 测试流量耗时采集：仅带 X-Test-Run-Id 头或 API_REQUEST_LOG_ALL=true 时入库
app.add_middleware(RequestLogMiddleware)
app.middleware("http")(agent_attribution_middleware)


@app.middleware("http")
async def retired_supplier_routes(request: Request, call_next):
    path = request.url.path
    if settings.llm_channel == "all-in-one" and (
        path == "/api/account/balance" or any(path == prefix or path.startswith(prefix + "/") for prefix in ("/api/admin/runninghub", "/api/admin/kling"))
    ):
        return JSONResponse(status_code=410, content={"detail": "旧渠道接口已停用，请使用平台模型和积分接口"})
    return await call_next(request)


app.include_router(image_download_router)
app.include_router(mv_export_router)
app.include_router(domain_router)
app.include_router(task_video_model_router)
app.include_router(creative_router)
app.include_router(admin_router)
app.include_router(model_options_router)
app.include_router(generation_preferences_router)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    detail = str(exc.detail)
    error_code = await record_api_error(request, status_code=exc.status_code, error_type=type(exc).__name__, message=detail)
    return JSONResponse(
        status_code=exc.status_code, content={"detail": detail, "errorCode": error_code}, headers=exc.headers, background=getattr(request.state, "client_error_write", None)
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    def translated(item: dict) -> str:
        field = ".".join(str(value) for value in item["loc"] if value not in {"body", "query", "path"}) or "请求参数"
        kind, context = item.get("type", ""), item.get("ctx") or {}
        messages = {
            "missing": "不能为空",
            "string_type": "必须是文本",
            "list_type": "必须是数组",
            "bool_type": "必须是布尔值",
            "int_type": "必须是整数",
            "int_parsing": "必须是整数",
            "float_type": "必须是数值",
            "float_parsing": "必须是数值",
            "literal_error": "不是支持的选项",
            "string_too_short": f"长度不能少于 {context.get('min_length')} 个字符",
            "string_too_long": f"长度不能超过 {context.get('max_length')} 个字符",
            "greater_than": f"必须大于 {context.get('gt')}",
            "greater_than_equal": f"必须大于等于 {context.get('ge')}",
            "less_than": f"必须小于 {context.get('lt')}",
            "less_than_equal": f"必须小于等于 {context.get('le')}",
        }
        return f"{field}：{messages.get(kind, '格式或取值不正确')}"

    message = "；".join(translated(item) for item in exc.errors())
    error_code = await record_api_error(request, status_code=422, error_type=type(exc).__name__, message=message, payload=await request_payload(request))
    return JSONResponse(status_code=422, content={"detail": message, "errorCode": error_code}, background=getattr(request.state, "client_error_write", None))


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error_code = await record_api_error(request, status_code=500, error_type=type(exc).__name__, message=type(exc).__name__, exc=exc)
    return JSONResponse(status_code=500, content={"detail": "服务器内部错误", "errorCode": error_code})


def sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def require_active_model(db: AsyncSession, code: str, modality: str) -> tuple[AiModelModel, AiProviderModel]:
    if settings.llm_channel == "all-in-one" and not code.endswith("-all-in-one"):
        raise HTTPException(422, "旧渠道模型已停用，请选择平台模型")
    if modality == "video":
        from .all_in_one_catalog import VIDEO_MODEL_CODES

        if code not in VIDEO_MODEL_CODES:
            raise HTTPException(422, "该视频模型已退役，请选择当前视频模型")
    row = (
        await db.execute(
            select(AiModelModel, AiProviderModel)
            .join(AiProviderModel, AiProviderModel.id == AiModelModel.provider_id)
            .where(
                AiModelModel.code == code,
                AiModelModel.modality == modality,
                AiModelModel.status == "active",
                AiModelModel.deleted_at.is_(None),
                AiProviderModel.status == "active",
                AiProviderModel.deleted_at.is_(None),
            )
        )
    ).one_or_none()
    if not row:
        label = {"chat": "文本", "image": "图片", "video": "视频", "audio": "音频"}.get(modality, "生成")
        raise HTTPException(422, f"不支持或已停用的{label}模型：{code}")
    if row[1].code == "toapis" and modality == "image" and not settings.toapis_api_key:
        raise HTTPException(422, "ToAPIs 图片渠道尚未配置 API Key，请联系管理员")
    if row[1].code == "all-in-one" and not settings.all_in_one_api_key:
        raise HTTPException(422, "all in one 渠道尚未配置 API Key，请联系管理员")
    return row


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


@app.get("/api/health")
async def health(response: Response) -> dict:
    postgres, redis = await database_ok(), await redis_ok()
    if not postgres or not redis:
        response.status_code = 503
    return {"ok": postgres and redis}


@app.get("/api/release")
async def release_info() -> dict:
    """返回实际部署完成标识；文件由部署脚本在全部服务健康后更新。"""
    path = Path("/run/deployment/info.json")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": None, "deployedAt": None}
    return {
        "version": str(payload.get("version") or "") or None,
        "deployedAt": str(payload.get("deployedAt") or "") or None,
    }


@app.get("/api/account/balance")
async def account_balance(_user: CurrentUser, force: bool = False) -> dict:
    return await query_provider_balances(force=force)


@app.get("/api/account/all-in-one-credits")
async def all_in_one_credits(_user: CurrentUser) -> dict:
    return await query_all_in_one_credits()


@app.post("/api/auth/login")
async def auth_login(payload: LoginCreate, request: Request, response: Response, db: AsyncSession = Depends(database_session)) -> dict:
    client_ip = request.client.host if request.client else "unknown"
    username = payload.username.strip().lower()
    identities = (
        hashlib.sha256(f"ip\0{client_ip}".encode()).hexdigest(),
        hashlib.sha256(f"username\0{username}".encode()).hexdigest(),
    )
    try:
        reservation = await reserve_login_attempt(identities, settings.login_rate_limit_attempts, settings.login_rate_limit_window_seconds)
    except Exception:
        logger.exception("登录限流存储不可用")
        raise HTTPException(503, "登录服务暂不可用，请稍后重试", headers={"Retry-After": "5"}) from None
    if reservation is None:
        raise HTTPException(
            429,
            "登录尝试过于频繁，请稍后再试",
            headers={"Retry-After": str(settings.login_rate_limit_window_seconds)},
        )
    user = await login(payload.username, payload.password, db)
    if not user:
        raise HTTPException(401, "用户名或密码错误")
    try:
        await release_login_attempt(identities, reservation)
    except Exception:
        logger.exception("清理登录限流计数失败")
    return await issue_tokens(user, request, response, db)


@app.post("/api/auth/refresh")
async def auth_refresh(request: Request, response: Response, refresh: Annotated[str | None, Depends(refresh_cookie_value)], db: AsyncSession = Depends(database_session)) -> dict:
    tokens = await rotate_refresh(refresh, request, response, db)
    if not tokens:
        clear_refresh_cookie(response)
        raise HTTPException(401, "刷新凭证无效或已过期")
    return tokens


@app.post("/api/auth/logout")
async def auth_logout(response: Response, credentials: LogoutCredentials, refresh: Annotated[str | None, Depends(refresh_cookie_value)]) -> dict:
    await revoke_refresh(refresh, credentials)
    clear_refresh_cookie(response)
    return {"ok": True}


@app.get("/api/auth/me")
async def auth_me(user: CurrentUser) -> dict:
    return user_public(user)


@app.post("/api/auth/change-password")
async def change_password(
    payload: PasswordChange,
    request: Request,
    response: Response,
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
) -> dict:
    await db.refresh(user, with_for_update=True)
    if not await password_work(verify_password, user.password_hash, payload.current_password):
        raise HTTPException(422, "当前密码错误")
    if payload.current_password == payload.new_password:
        raise HTTPException(422, "新密码不能与当前密码相同")
    user.password_hash = await password_work(hash_password, payload.new_password)
    user.must_change_password = False
    user.auth_version += 1
    await revoke_all_refresh_tokens(user.id, db)
    tokens = await issue_tokens(user, request, response, db)
    return {"ok": True, **tokens}


@app.post("/api/uploads")
async def upload(user: CurrentUser, file: UploadFile = File(...), category: str = "uploads") -> dict:
    validate_media_upload(file)
    limit = MAX_IMAGE_BYTES if (file.content_type or "").startswith("image/") else 100 * 1024**2
    content = await file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(413, f"文件不能超过 {limit // 1024**2}MB")
    key = safe_key(f"users/{user.id}/{category}", file.filename or "upload.bin")
    if (file.content_type or "").startswith("image/"):
        try:
            thumbnail = await image_thumbnail(content, file.content_type)
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise HTTPException(422, "图片文件无法解析") from exc
        storage = get_storage()
        url = await storage.put_bytes(key, content, file.content_type)
        thumbnail_url = await storage.put_bytes(f"{key.rsplit('.', 1)[0]}-thumbnail.jpg", thumbnail, "image/jpeg")
    else:
        from .upload_validation import validate_av_content

        await validate_av_content(file.filename or "", file.content_type or "", content)
        url = await get_storage().put_bytes(key, content, file.content_type)
        thumbnail_url = None
    return {"url": url, "thumbnailUrl": thumbnail_url, "key": key, "filename": file.filename}


@app.post("/api/uploads/import")
async def remote_import(payload: RemoteImportCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    async def authorize(url: str):
        await validate_platform_references(db, user.id, [url])

    await authorize(payload.url)
    try:
        url = await import_remote(payload.url, f"users/{user.id}/{payload.category}", payload.filename, validate_media=True, authorize_source=authorize)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"url": url}


@app.post("/api/storyboards/ass")
async def create_ass_storyboard(
    user: CurrentUser,
    project_id: str = Form(...),
    song_id: str = Form(...),
    ass_file: UploadFile = File(...),
    audio_file: UploadFile | None = File(None),
    digital_human_ids: str = Form("[]"),
    extra_requirement: str = Form(""),
    ratio: Literal["16:9", "9:16", "4:3", "1:1"] = Form("16:9"),
    resolution: Literal["480p", "720p", "1080p", "4k"] = Form("480p"),
    image_model: str = Form("nano-banana-2.1-all-in-one"),
    image_resolution: Literal["1K", "1.5K", "2K", "4K"] = Form("1K"),
    video_model: str = Form("doubao-seedance-2.0-all-in-one"),
    db: AsyncSession = Depends(database_session),
) -> dict:
    await owned_project(db, user.id, project_id)
    selected_image_model, _ = await require_active_model(db, image_model, "image")
    validate_image_selection(image_model, selected_image_model.capabilities or {}, size=ratio, resolution=image_resolution)
    selected_video_model, _ = await require_active_model(db, video_model, "video")
    video_caps = selected_video_model.capabilities or {}
    validate_video_references(
        VideoGenerationCreate(model=video_model, prompt="ASS configuration", ratio=ratio, resolution=resolution, duration=normalize_video_duration(5, video_caps)), video_caps
    )
    if not ass_file.filename or not ass_file.filename.lower().endswith(".ass"):
        raise HTTPException(422, "仅支持 .ass 文件")
    number_candidates = list(dict.fromkeys(re.findall(r"(?<!\d)\d{5,}(?!\d)", ass_file.filename)))
    if not number_candidates:
        raise HTTPException(422, "ASS 文件名中未找到歌曲数字编号，请使用包含歌曲编号的文件名")
    profiles = list(
        (await db.execute(select(SongEmotionProfileModel).where(SongEmotionProfileModel.song_code.in_(number_candidates), SongEmotionProfileModel.deleted_at.is_(None))))
        .scalars()
        .all()
    )
    if not profiles:
        raise HTTPException(422, f"ASS 文件名中的编号 {', '.join(number_candidates)} 未匹配到歌曲情感标注数据")
    if len(profiles) > 1:
        raise HTTPException(422, "ASS 文件名包含多个可匹配的歌曲编号，请保留唯一编号")
    emotion = profiles[0]
    if song_id.strip() and song_id.strip() != emotion.song_code:
        raise HTTPException(422, f"输入的歌曲编号 {song_id.strip()} 与 ASS 文件名编号 {emotion.song_code} 不一致")
    emotion_context = {
        "songCode": emotion.song_code,
        "songName": emotion.song_name,
        "artists": emotion.artists,
        "primaryCategory": emotion.primary_category,
        "secondaryCategory": emotion.secondary_category,
        "tertiaryCategory": emotion.tertiary_category,
        "materialCategory": emotion.material_category,
        "seasons": emotion.seasons,
        "atmosphere": emotion.atmosphere,
    }
    content = await ass_file.read(5 * 1024 * 1024 + 1)
    if not content or len(content) > 5 * 1024 * 1024:
        raise HTTPException(422, "ASS 文件必须大于 0 且不超过 5MB")
    try:
        role_ids = json.loads(digital_human_ids)
        if not isinstance(role_ids, list) or not all(isinstance(value, str) for value in role_ids):
            raise ValueError
    except (json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(422, "digital_human_ids 必须是字符串数组") from exc
    visible = await visible_humans(db, user.id, role_ids)
    if len({item.id for item in visible}) != len(set(role_ids)):
        raise HTTPException(422, "包含不可用角色")
    try:
        cues, encoding = parse_ass(content)
        segments = group_cues(cues)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    ass_url = await get_storage().put_bytes(safe_key(f"users/{user.id}/ass", ass_file.filename), content, ass_file.content_type)
    project_audio: ProjectAudioAssetModel | None = None
    if audio_file and audio_file.filename:
        if not audio_file.filename.lower().endswith(".mp3") or (audio_file.content_type or "").lower().split(";", 1)[0] not in ALLOWED_UPLOAD_TYPES[".mp3"]:
            raise HTTPException(422, "审核音频仅支持 MP3 文件")
        audio_content = await audio_file.read(ASS_AUDIO_MAX_BYTES + 1)
        if not audio_content or len(audio_content) > ASS_AUDIO_MAX_BYTES:
            raise HTTPException(422, "MP3 文件必须大于 0 且不超过 100MB")
        audio_duration = await probe_audio_duration(audio_content)
        audio_url = await get_storage().put_bytes(
            safe_key(f"users/{user.id}/project-audio/{project_id}", audio_file.filename),
            audio_content,
            audio_file.content_type,
        )
        now = utcnow()
        await db.scalar(select(ProjectModel.id).where(ProjectModel.id == project_id).with_for_update())
        existing_audio = list(
            (
                await db.execute(
                    select(ProjectAudioAssetModel).where(
                        ProjectAudioAssetModel.project_id == project_id,
                        ProjectAudioAssetModel.user_id == user.id,
                        ProjectAudioAssetModel.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        for item in existing_audio:
            item.is_current = False
            item.deleted_at = now
        project_audio = ProjectAudioAssetModel(
            id=uid("paudio"),
            project_id=project_id,
            user_id=user.id,
            original_filename=audio_file.filename,
            audio_url=audio_url,
            mime_type=audio_file.content_type or "audio/mpeg",
            file_size=len(audio_content),
            duration_seconds=audio_duration,
            is_current=True,
        )
        db.add(project_audio)
    title = f"{emotion.song_name} – {emotion.song_code}"
    task = ProjectTaskModel(
        id=uid("task"),
        project_id=project_id,
        title=title,
        storyboard_type="ass",
        status="parsed",
        source_ass_url=ass_url,
        extra_requirement=extra_requirement.strip(),
        overall_prompt=extra_requirement.strip(),
        storyboard_config={
            "songId": emotion.song_code,
            "songEmotion": emotion_context,
            "ratio": ratio,
            "resolution": resolution,
            "imageModel": image_model,
            "imageResolution": image_resolution,
            "videoModel": video_model,
            "audioTrackVisible": bool(project_audio),
            "audioOffsetSeconds": 0,
            "meta": {"encoding": encoding, "dialogues": len(cues), "segments": len(segments)},
        },
    )
    db.add(task)
    await db.flush()
    for index, human_id in enumerate(role_ids):
        db.add(ProjectCastModel(id=uid("cast"), project_task_id=task.id, digital_human_id=human_id, sort_order=index))
    result_lines = []
    for index, value in enumerate(segments):
        source_duration = round(max(0.0, float(value.get("end") or 0) - float(value.get("start") or 0)), 2)
        gap_before = round(max(0.0, float(value.get("start") or 0) - float(segments[index - 1].get("end") or value.get("start") or 0)), 2) if index else 0.0
        gap_after = round(max(0.0, float(segments[index + 1].get("start") or value.get("end") or 0) - float(value.get("end") or 0)), 2) if index + 1 < len(segments) else 0.0
        planned_duration = float(normalize_video_duration(source_duration, video_model))
        shot_options = {
            "ratio": ratio,
            "resolution": resolution,
            "imageModel": image_model,
            "imageResolution": image_resolution,
            "videoModel": video_model,
            "duration": normalize_video_duration(source_duration, video_model),
            "materialDuration": source_duration,
            "segmentType": value.get("segmentType", "lyric"),
            "timelineLabel": value.get("timelineLabel") or value.get("lyrics", ""),
            "sourceDuration": source_duration,
            "gapBefore": gap_before,
            "gapAfter": gap_after,
            "gapAfterAllocation": "none",
            "outlineStatus": "pending",
        }
        line = StoryboardLineModel(
            id=uid("line"),
            project_task_id=task.id,
            sort_order=index,
            source="ass",
            shot_type="empty",
            lyrics=value.get("lyrics", ""),
            start_time=value.get("start"),
            end_time=value.get("end"),
            planned_duration=planned_duration,
            scene_prompt="",
            shot_prompt="",
            shot_options=shot_options,
            generation_status="pending",
        )
        db.add(line)
        await db.flush()
        result_lines.append(
            {
                **value,
                "id": line.id,
                "shotType": "empty",
                "plannedDuration": planned_duration,
                "shotOptions": shot_options,
                "scenePrompt": "",
                "shotPrompt": "",
                "digitalHumanIds": [],
                "generationStatus": "pending",
            }
        )
    await db.commit()
    return {
        "title": title,
        "cast": role_ids,
        "taskId": task.id,
        "projectId": project_id,
        "sourceAssUrl": ass_url,
        "status": "parsed",
        "songEmotion": emotion_context,
        "lines": result_lines,
        "projectAudio": project_audio_json(project_audio),
    }


async def generation_context(user: UserModel, task_id: str | None, line_id: str | None, db: AsyncSession) -> tuple[str | None, str | None, str | None]:
    if not task_id and not line_id:
        return None, None, None
    if line_id:
        line = await owned_line(db, user.id, line_id)
        task = await owned_task(db, user.id, line.project_task_id)
        if task_id and task.id != task_id:
            raise HTTPException(422, "分镜不属于指定子项目")
    else:
        task = await owned_task(db, user.id, task_id or "")
    return task.project_id, task.id, line_id


async def _check_concurrency(db: AsyncSession, user_id: str, kind: str, limit: int) -> None:
    """检查单用户同类型生成任务的并发数，超限抛出 429。"""
    from sqlalchemy import func

    count = (
        await db.execute(
            select(func.count(GenerationJobModel.id)).where(
                GenerationJobModel.user_id == user_id,
                GenerationJobModel.kind == kind,
                GenerationJobModel.deleted_at.is_(None),
                GenerationJobModel.status.in_(("queued", "running")),
            )
        )
    ).scalar_one()
    if count >= limit:
        label = "视频" if kind == "video" else "图片"
        raise HTTPException(429, f"同时进行的{label}生成已达上限（{limit}个），请等待部分任务完成后再提交")


async def validate_platform_references(db: AsyncSession, user_id: str, urls: list[str]) -> None:
    try:
        private = {url for url in urls if is_platform_storage_host(url) and not is_user_owned_tos_url(url, user_id)}
    except ValueError as exc:
        raise HTTPException(422, "参考素材地址无效") from exc
    if not private:
        return
    rows = (
        await db.execute(
            select(DigitalHumanModel.avatar_url, DigitalHumanModel.avatar_thumbnail_url).where(
                DigitalHumanModel.scope == "system",
                DigitalHumanModel.deleted_at.is_(None),
                DigitalHumanModel.status == "active",
                or_(DigitalHumanModel.avatar_url.in_(private), DigitalHumanModel.avatar_thumbnail_url.in_(private)),
            )
        )
    ).all()
    if private.difference(url for row in rows for url in row):
        raise HTTPException(422, "平台参考素材必须属于当前用户或系统人物")


async def store_inline_reference(reference: str, user_id: str) -> str:
    if not reference.startswith("data:"):
        return reference
    try:
        header, data = reference.split(",", 1)
        mime_type = header.removeprefix("data:").removesuffix(";base64")
        if header != f"data:{mime_type};base64" or mime_type not in {"image/png", "image/jpeg", "image/webp"} or len(data) > 4 * (MAX_IMAGE_BYTES // 3 + 1):
            raise ValueError("不支持的内联图片")
        content = base64.b64decode(data, validate=True)
        key = safe_key(f"users/{user_id}/references", "image." + mime_type.split("/")[-1])
        url, _ = await put_image_with_thumbnail(key, content, mime_type)
        return url
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(422, "内联参考图片无法解析") from exc


async def _portrait_prompt(description: str, style: str) -> str:
    """数字人定妆照提示词：模板在提示词注册中心（portrait.digital_human_ref），描述/风格的条件拼接逻辑留在代码。"""
    parts = []
    if description.strip():
        parts.append(f"角色描述：{description.strip()}")
    # style 是资产分类（如“男/女/古风”），仅为兼容旧客户端保留参数，不能作为画面要求。
    extra = "。".join(parts) + "。" if parts else ""
    return (await get_prompt("portrait.digital_human_ref")).render(extra=extra)


@app.post("/api/generations/images/portrait-prompt")
async def preview_portrait_prompt(payload: PortraitPromptParams, user: CurrentUser) -> dict:
    """按当前注册中心模板拼装定妆照提示词（不调模型、不落库）；前端用于草稿恢复与重生兜底。"""
    return {"prompt": await _portrait_prompt(payload.description, payload.style)}


def _scene_image_digest(payload: ImageGenerationCreate) -> str:
    values = payload.model_dump(exclude={"project_task_id", "storyboard_line_id"})
    values["images"] = [hashlib.sha256(ref.encode()).hexdigest() for ref in payload.images]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@app.post("/api/generations/images", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def create_image_generation(payload: ImageGenerationCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    from .generation_preferences import apply_media_preference

    if payload.model:
        await require_active_model(db, payload.model, "image")
    await apply_media_preference(db, user.id, "image", payload)
    if payload.portrait is not None:
        payload.prompt = await _portrait_prompt(payload.portrait.description, payload.portrait.style)
    if not payload.prompt.strip():
        raise HTTPException(422, "prompt 与 portrait 至少提供其一")
    # 人物身份卡与场景图默认使用 all in one Nano Banana，并固化实际模型供 Worker 和用量对账。
    if not payload.model and (payload.portrait is not None or payload.purpose == "digital_human"):
        payload.model = settings.digital_human_image_model
    model, provider = await require_active_model(db, payload.model or settings.image_model, "image")
    payload.model = model.code
    validate_image_selection(
        model.code,
        model.capabilities or {},
        size=payload.size,
        resolution=payload.resolution,
        purpose=payload.purpose,
        images=payload.images,
        quality=payload.quality,
    )
    await validate_platform_references(db, user.id, payload.images)
    project_id, task_id, line_id = await generation_context(user, payload.project_task_id, payload.storyboard_line_id, db)
    digest = None
    if line_id and payload.purpose == "scene":
        digest = _scene_image_digest(payload)
        if db.get_bind().dialect.name == "postgresql":
            # Serialize this shot across API replicas, without holding the user's
            # quota lock during reference uploads.
            await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("scene-image:" + line_id, 0))))
        existing = await db.scalar(
            select(GenerationJobModel)
            .where(
                GenerationJobModel.user_id == user.id,
                GenerationJobModel.storyboard_line_id == line_id,
                GenerationJobModel.kind == "image",
                GenerationJobModel.deleted_at.is_(None),
            )
            .order_by(GenerationJobModel.created_at.desc())
            .limit(1)
        )
        if existing and (existing.status in {"queued", "running"} or needs_provider_reconciliation(existing)):
            previous = existing.request or {}
            prior_digest = previous.get("_sceneImageDigest")
            if not prior_digest:
                prior_digest = _scene_image_digest(ImageGenerationCreate.model_validate(previous))
            if digest != prior_digest:
                raise HTTPException(409, "此镜头已有不同参数的图片工单，请先等待或核对原工单")
            return jobs._from_model(existing).public()
    payload.images = [await store_inline_reference(reference, user.id) for reference in payload.images]
    await db.execute(select(UserModel.id).where(UserModel.id == user.id).with_for_update())
    await _check_concurrency(db, user.id, "image", settings.image_generation_concurrency)
    await consume_daily_quota(db, user_id=user.id, category="image", commit=False)
    job = await jobs.enqueue(
        db,
        "image",
        {**generation_request_snapshot(payload, model, provider), **({"_sceneImageDigest": digest} if digest else {})},
        user_id=user.id,
        project_id=project_id,
        project_task_id=task_id,
        storyboard_line_id=line_id,
    )
    await db.commit()
    await jobs.dispatch(job, lambda item: generate_image(payload, item))
    # 响应携带最终生效的 prompt（portrait 模式由后端拼装），供前端落库 avatarPrompt
    return {**job.public(), "prompt": payload.prompt}


async def _identity_reference_indices(db: AsyncSession, image_urls: list[str], *, user_id: str) -> set[int]:
    """Return one-based positions that are system or current-user character identity cards."""
    if not image_urls:
        return set()
    humans = (
        (
            await db.execute(
                select(DigitalHumanModel).where(
                    DigitalHumanModel.deleted_at.is_(None),
                    or_(DigitalHumanModel.scope == "system", DigitalHumanModel.user_id == user_id),
                    or_(DigitalHumanModel.avatar_url.in_(image_urls), DigitalHumanModel.avatar_thumbnail_url.in_(image_urls)),
                )
            )
        )
        .scalars()
        .all()
    )
    identity_urls = {url for human in humans for url in (human.avatar_url, human.avatar_thumbnail_url) if url}
    return {index for index, url in enumerate(image_urls, 1) if url in identity_urls}


async def _resolve_asset_avatar_urls(db: AsyncSession, image_urls: list[str], *, user_id: str | None = None) -> list[str]:
    """把人物 TOS 原图替换为英合供应商账号下的 asset://。"""
    if not image_urls:
        return image_urls
    humans = (
        (
            await db.execute(
                select(DigitalHumanModel).where(
                    DigitalHumanModel.deleted_at.is_(None),
                    or_(DigitalHumanModel.scope == "system", DigitalHumanModel.user_id == user_id) if user_id else True,
                    DigitalHumanModel.asset_avatar_url.isnot(None),
                    DigitalHumanModel.asset_avatar_url != "",
                )
            )
        )
        .scalars()
        .all()
    )
    lookup: dict[str, str] = {}
    for human in humans:
        asset_url = human.asset_avatar_url
        lookup[human.avatar_url] = asset_url
        if human.avatar_thumbnail_url:
            lookup[human.avatar_thumbnail_url] = asset_url
    return [lookup.get(url, url) for url in image_urls]


@app.post("/api/generations/videos", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def create_video_generation(payload: VideoGenerationCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    job = await _enqueue_video_generation(payload, user, db)
    if not getattr(job, "reused", False):
        await reserve_video_admission(db, user.id, already_enqueued=True)
    await db.commit()
    if not getattr(job, "reused", False):
        await jobs.dispatch(job, lambda item: generate_video(payload, item))
    return job.public()


async def _enqueue_video_generation(payload: VideoGenerationCreate, user: UserModel, db: AsyncSession, *, catalogs: dict | None = None) -> Job:
    from .generation_preferences import apply_media_preference

    original_input = payload.model_dump(mode="json", exclude={"request_id"})
    if not payload.require_requested_route:
        original_input.pop("require_requested_route", None)
    await db.scalar(select(UserModel).where(UserModel.id == user.id).with_for_update().execution_options(populate_existing=True))
    project_id, task_id, line_id = await generation_context(user, payload.project_task_id, payload.storyboard_line_id, db)
    # 重放原请求不读取新偏好，也不要求原模型/渠道仍可用于新生成。
    if payload.request_id:
        existing = await db.scalar(
            select(GenerationJobModel)
            .where(
                GenerationJobModel.user_id == user.id,
                GenerationJobModel.kind == "video",
                GenerationJobModel.storyboard_line_id == line_id,
                GenerationJobModel.deleted_at.is_(None),
                GenerationJobModel.request["request_id"].as_string() == payload.request_id,
            )
            .order_by(GenerationJobModel.created_at.desc())
            .limit(1)
        )
        if existing:
            snapshot = existing.request or {}
            previous_input = snapshot.get("_originalSubmissionInput") or snapshot.get("_submissionInput")
            if previous_input != original_input:
                raise HTTPException(409, "同一请求标识的参数不能更改，请核对原任务")
            reused = jobs._from_model(existing)
            reused.reused = True
            return reused
    if payload.model:
        await require_active_model(db, payload.model, "video")
    await apply_media_preference(db, user.id, "video", payload, catalogs=catalogs)
    model, provider = await require_active_model(db, payload.model or settings.video_model, "video")
    if task_id:
        await lock_video_task(db, task_id)
    task = await db.get(ProjectTaskModel, task_id) if task_id else None
    line = await db.get(StoryboardLineModel, line_id) if line_id else None
    if task:
        await db.refresh(task)
    if line:
        await db.refresh(line)
    preferred_video = (user.generation_preferences or {}).get("video") or {}
    line_model = (line.shot_options or {}).get("videoModel") if line else None
    if (
        task
        and (task.storyboard_config or {}).get("videoModelRevision")
        and line
        and (not preferred_video or preferred_video.get("model") == line_model)
        and original_input.get("model") != line_model
    ):
        raise HTTPException(409, "该分镜的视频模型已更新，请刷新页面后再生成")
    await validate_platform_references(db, user.id, [*payload.image_urls, *payload.video_urls, *payload.audio_urls])
    identity_indices = await _identity_reference_indices(db, payload.image_urls, user_id=user.id)
    if provider.code == "all-in-one" and model.provider_model_id == "seedance-2.0":
        if "person_asset_mode" not in payload.model_fields_set and identity_indices:
            payload.person_asset_mode = True
            payload.person_reference_indices = sorted(identity_indices)
    elif payload.person_asset_mode:
        raise HTTPException(422, "人物资产模式仅支持 all in one SD2.0")
    submission_input = payload.model_dump(mode="json", exclude={"request_id"})
    if not payload.require_requested_route:
        submission_input.pop("require_requested_route", None)
    submission_input["model"] = model.code
    if line_id:
        candidates = (
            await db.scalars(
                select(GenerationJobModel)
                .where(
                    GenerationJobModel.user_id == user.id,
                    GenerationJobModel.storyboard_line_id == line_id,
                    GenerationJobModel.kind == "video",
                    GenerationJobModel.deleted_at.is_(None),
                    or_(
                        GenerationJobModel.status.in_(("queued", "running")),
                        unverified_video_failure(),
                        GenerationJobModel.phase.in_(("manual_review", "auto_reconciling")),
                        (GenerationJobModel.status == "failed") & GenerationJobModel.provider_task_id.isnot(None) & GenerationJobModel.error.contains("核查原任务"),
                        GenerationJobModel.request["request_id"].as_string() == payload.request_id if payload.request_id else False,
                    ),
                )
                .order_by(GenerationJobModel.created_at.desc())
            )
        ).all()
        # The user/task locks above serialize concurrent submissions across API processes.
        existing = next((row for row in candidates if payload.request_id and (row.request or {}).get("request_id") == payload.request_id), None)
        if existing is None:
            existing = next((row for row in candidates if row.status in {"queued", "running"} or needs_provider_reconciliation(row)), None)
        if existing is not None:
            if automatic_reconciliation(existing):
                raise HTTPException(409, f"正在自动核对并恢复原视频，无需重新生成，不会重复扣费。工单：{existing.id}")
            if needs_provider_reconciliation(existing):
                raise HTTPException(409, f"待人工核对，不能重新生成。请联系开发人员处理。工单：{existing.id}")
            if (existing.request or {}).get("_submissionInput") != submission_input:
                raise HTTPException(409, "该镜头已有生成请求，请先核对原任务；不同参数不能覆盖或重复提交")
            reused = jobs._from_model(existing)
            reused.reused = True
            return reused
    validate_video_references(payload, dict(model.capabilities or {}))
    is_h3 = bool((model.capabilities or {}).get("h3Modes"))
    if is_h3:
        validate_h3_mode_inputs(payload)
    if (model.capabilities or {}).get("providerProtocol") == "kling-native":
        try:
            kling_image_inputs(payload, identity_reference=bool(identity_indices))
        except ProviderError as exc:
            raise HTTPException(422, str(exc)) from exc
    if identity_indices:
        wardrobe = dict((line.shot_options or {}).get("wardrobeByCharacter") or {}) if line else {}
        task_config = dict(task.storyboard_config or {}) if task else {}
        season = str(task_config.get("season") or ((task_config.get("songEmotion") or {}).get("seasons")) or "").strip()
        payload.prompt = compile_identity_safe_video_prompt(payload.prompt, wardrobe, season=season)
    # 仅 Seedance 使用火山人物 asset:// 协议。HappyHorse/Wan/Kling 等英和模型
    # 仍须收到公网图片 URL，不能因为共用 provider.code 而误替换成私有资产链接。
    provider_protocol = str((model.capabilities or {}).get("providerProtocol") or "")
    if provider.code == "yinghe" and model.provider_model_id != "MiniMax-H3" and not provider_protocol:
        payload.image_urls = await _resolve_asset_avatar_urls(db, payload.image_urls, user_id=user.id)
    if line:
        payload.prompt = append_shot_quality_requirements(payload.prompt, shot_type=line.shot_type)
    h3_compilation = compile_h3_prompt(payload, identity_reference_indices=identity_indices) if is_h3 else None
    if h3_compilation:
        payload.prompt = h3_compilation.prompt
        if line:
            payload.prompt = append_shot_quality_requirements(payload.prompt, shot_type=line.shot_type)
    source_prompt = payload.prompt
    general_random_safety = False
    if task and task.storyboard_type == "general_random" and line and not is_h3:
        payload.prompt, general_random_safety = compile_general_random_provider_prompt(
            payload.prompt,
            shot_type=line.shot_type,
            shot_index=line.sort_order,
        )
    snapshot = generation_request_snapshot(payload, model, provider)
    snapshot["_originalSubmissionInput"] = original_input
    snapshot["_submissionInput"] = submission_input
    snapshot["_identityReferenceIndices"] = sorted(identity_indices)
    if task and task.storyboard_type == "general_random" and line and not is_h3:
        snapshot.update(
            {
                "_sourcePrompt": source_prompt,
                "_compiledPrompt": payload.prompt,
                "_promptCompiler": "general-random-provider-safety",
                "_promptCompilerVersion": 1,
                "_allowContentSafetyRetry": True,
                "_generalRandomSafetyCompiled": general_random_safety,
                "_shotType": line.shot_type,
                "_shotIndex": line.sort_order,
            }
        )
    if task_id and line_id:
        if task and task.storyboard_type == "general" and (task.storyboard_config or {}).get("cast_selection_mode") == "none" and line and line.shot_type == "character":
            snapshot["_generalCharacterTextFallback"] = True
    if h3_compilation:
        snapshot.update(
            {
                "_sourcePrompt": h3_compilation.source_prompt,
                "_compiledPrompt": payload.prompt,
                "_h3Mode": h3_compilation.mode,
                "_promptCompiler": h3_compilation.compiler,
                "_promptCompilerVersion": h3_compilation.version,
                "_referenceBindings": h3_compilation.reference_bindings,
                "_promptWarnings": list(h3_compilation.warnings),
                "_workflowVersion": (model.capabilities or {}).get("workflowVersion"),
                "_referenceImageCount": len(payload.image_urls),
                "_identityReferenceIndices": sorted(identity_indices),
                "_referenceVideoCount": len(payload.video_urls),
                "_referenceAudioCount": len(payload.audio_urls),
            }
        )
    job = await jobs.enqueue(
        db,
        "video",
        snapshot,
        user_id=user.id,
        project_id=project_id,
        project_task_id=task_id,
        storyboard_line_id=line_id,
    )
    return job


@app.post("/api/generations/videos/batch", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def create_video_generations_batch(
    payload: VideoGenerationBatchCreate,
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
) -> dict:
    """一次受理最多200个视频工单；每个工单仍独立持久化、计费、重试和回填素材。"""
    # Replays do not consume quota, reserve funds or dispatch the original job again.
    from .generation_preferences import fetch_channels, visible_model

    preference = (user.generation_preferences or {}).get("video") or {}
    specified = [item for item in payload.items if (preference.get("channel") if preference else item.channel)]
    catalogs = {}
    if specified:
        request_key = GenerationJobModel.request["request_id"].as_string()
        known = set(
            (
                await db.execute(
                    select(GenerationJobModel.storyboard_line_id, request_key).where(
                        GenerationJobModel.user_id == user.id,
                        GenerationJobModel.deleted_at.is_(None),
                        GenerationJobModel.kind == "video",
                        request_key.in_([item.request_id for item in specified if item.request_id]),
                    )
                )
            ).all()
        )
        codes = {preference.get("model") or item.model or settings.video_model for item in specified if (item.storyboard_line_id, item.request_id) not in known}
        for code in sorted(codes):
            model = await visible_model(db, code)
            catalogs[model.provider_model_id] = await fetch_channels(model.provider_model_id, user.id)
    pending = [(item, await _enqueue_video_generation(item, user, db, catalogs=catalogs)) for item in payload.items]
    new_items = [item for item, job in pending if not getattr(job, "reused", False)]
    if new_items:
        await reserve_video_admission(db, user.id, count=len(new_items), already_enqueued=True)
    try:
        estimate = await ensure_video_batch_balance(new_items) if new_items else {}
    except ValueError as exc:
        raise HTTPException(402, str(exc)) from exc
    await db.commit()
    from .worker_queues import queue_for

    notified = set()
    dispatched = set()
    for request, job in pending:
        if not getattr(job, "reused", False) and job.id not in dispatched:
            dispatched.add(job.id)
            queue = queue_for(job.kind, job.request)
            await jobs.dispatch(job, lambda item, payload=request: generate_video(payload, item), wake=queue not in notified)
            notified.add(queue)
    jobs_output = [job.public() for _, job in pending]
    return {"count": len(jobs_output), "jobs": jobs_output, **estimate}


@app.get("/api/generations/{job_id}")
async def get_generation(job_id: str, user: CurrentUser) -> dict:
    job = await jobs.get(job_id, user.id)
    if not job:
        raise HTTPException(404, "生成任务不存在")
    return job.public()


@app.post("/api/generations/{job_id}/check-image")
async def check_image_generation(job_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    """Resume a known supplier task without submitting or consuming quota."""
    from . import all_in_one
    from .agent_attribution import attribution_context
    from .providers import check_existing_image

    owned = select(GenerationJobModel).where(
        GenerationJobModel.id == job_id,
        GenerationJobModel.user_id == user.id,
        GenerationJobModel.kind == "image",
        GenerationJobModel.deleted_at.is_(None),
    )
    row = await db.scalar(owned)
    if row is None:
        raise HTTPException(404, "图片生成任务不存在")
    job = jobs._from_model(row)
    if job.status != "failed" or not needs_provider_reconciliation(job):
        return job.public()
    task_id = job.provider_task_id
    provider = job.provider or (job.request or {}).get("_provider")
    if not task_id and provider == all_in_one.PROVIDER and job.idempotency_key:
        async with httpx.AsyncClient(timeout=8) as client:
            request = job.request or {}
            model = request.get("_providerModelId") or all_in_one.upstream_model(request.get("model", ""))

            with attribution_context(row.generation_origin or "business", row.agent_name or "", row.agent_run_id or "", row.test_run_id or ""):
                headers = all_in_one.headers(user_id=job.user_id, idempotency_key=job.idempotency_key)
                found = await all_in_one._lookup_submission(client, headers, model)
            task_id = found.json()["id"] if found is not None else None
    if not task_id:
        return job.public()

    row = await db.scalar(owned.with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(404, "图片生成任务不存在")
    if row.status != "failed" or not needs_provider_reconciliation(row):
        return jobs._from_model(row).public()
    row.provider = provider
    row.provider_task_id = task_id
    row.status, row.phase, row.error = "queued", "queued", None
    row.request = {**(row.request or {}), "_checkOriginalImage": True}
    row.finished_at = None
    row.worker_id = row.heartbeat_at = row.lease_expires_at = None
    recovered = jobs._from_model(row)
    await db.commit()
    await jobs.dispatch(recovered, check_existing_image)
    return recovered.public()


@app.post("/api/generations/status")
async def get_generation_status_batch(payload: GenerationStatusBatchRequest, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> list[dict]:
    """单次读取一组媒体任务状态，避免大批量生成时逐任务轮询压垮 API。"""
    job_ids = list(dict.fromkeys(payload.ids))
    rows = (
        (
            await db.execute(
                select(GenerationJobModel)
                .options(
                    load_only(
                        GenerationJobModel.id,
                        GenerationJobModel.kind,
                        GenerationJobModel.status,
                        GenerationJobModel.progress,
                        GenerationJobModel.result,
                        GenerationJobModel.error,
                        GenerationJobModel.phase,
                        GenerationJobModel.provider,
                        GenerationJobModel.request,
                        GenerationJobModel.provider_task_id,
                    )
                )
                .where(
                    GenerationJobModel.id.in_(job_ids),
                    GenerationJobModel.user_id == user.id,
                    GenerationJobModel.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": row.id,
            "kind": row.kind,
            "status": "running" if automatic_reconciliation(row) else row.status,
            "progress": row.progress,
            "result": row.result,
            "error": row.error,
            "phase": public_phase(row),
            "retryAllowed": row.status not in {"queued", "running"} and not needs_provider_reconciliation(row),
        }
        for row in rows
    ]


@app.post("/api/generations/observed")
async def acknowledge_generation_results(payload: GenerationObservedRequest, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    """Browser acknowledgement after a terminal result has crossed the response boundary."""
    now = utcnow()
    result = await db.execute(
        update(GenerationJobModel)
        .where(
            GenerationJobModel.id.in_(list(dict.fromkeys(payload.ids))),
            GenerationJobModel.user_id == user.id,
            GenerationJobModel.status.in_(("succeeded", "failed", "cancelled")),
            GenerationJobModel.first_result_observed_at.is_(None),
            GenerationJobModel.deleted_at.is_(None),
        )
        .values(first_result_observed_at=now, updated_at=now)
    )
    await db.commit()
    return {"observed": result.rowcount}


@app.get("/api/tasks/{task_id}/generations/active")
async def list_active_task_generations(task_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> list[dict]:
    """任务下仍在排队/执行中的媒体生成任务（页面刷新后前端据此恢复等待态）"""
    await owned_task(db, user.id, task_id)
    ranked = (
        select(
            GenerationJobModel.id,
            func.row_number()
            .over(partition_by=(GenerationJobModel.storyboard_line_id, GenerationJobModel.kind), order_by=(GenerationJobModel.created_at.desc(), GenerationJobModel.id.desc()))
            .label("rank"),
        )
        .where(GenerationJobModel.project_task_id == task_id, GenerationJobModel.user_id == user.id, GenerationJobModel.deleted_at.is_(None))
        .subquery()
    )
    rows = (
        await db.scalars(
            select(GenerationJobModel)
            .join(ranked, ranked.c.id == GenerationJobModel.id)
            .where(ranked.c.rank == 1)
            .options(
                load_only(
                    GenerationJobModel.id,
                    GenerationJobModel.kind,
                    GenerationJobModel.storyboard_line_id,
                    GenerationJobModel.progress,
                    GenerationJobModel.phase,
                    GenerationJobModel.status,
                    GenerationJobModel.provider,
                    GenerationJobModel.request,
                    GenerationJobModel.provider_task_id,
                    GenerationJobModel.created_at,
                    GenerationJobModel.provider_submitted_at,
                    GenerationJobModel.error,
                )
            )
        )
    ).all()
    return [
        {
            "id": row.id,
            "kind": row.kind,
            "storyboardLineId": row.storyboard_line_id,
            "progress": row.progress,
            "phase": public_phase(row),
            # 前端刷新后用服务端落库时间恢复等待秒数，避免从 0 重新计时。
            "createdAt": row.created_at.isoformat(),
            "providerSubmittedAt": row.provider_submitted_at.isoformat() if row.provider_submitted_at else None,
        }
        for row in rows
        if row.status in {"queued", "running"} or needs_provider_reconciliation(row)
    ]


@app.get("/api/generations/{job_id}/events")
async def generation_events(job_id: str, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> StreamingResponse:
    await db.close()
    if not await jobs.get(job_id, user.id):
        raise HTTPException(404, "生成任务不存在")

    async def stream():
        last = None
        while not await request.is_disconnected() and await stream_session_active(request, user.id):
            job = await jobs.get(job_id, user.id)
            if not job:
                return
            marker = (job.status, job.progress, job.updated_at)
            if marker != last:
                yield sse({"type": "job", "job": job.public()})
                last = marker
            if job.status in {"succeeded", "failed", "cancelled"}:
                return
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/api/chat/sessions")
async def list_chat_sessions(user: CurrentUser) -> list[dict]:
    return await chat_manager.list(user.id)


@app.post("/api/chat/sessions", status_code=201)
async def create_chat_session(payload: ChatSessionCreate, user: CurrentUser) -> dict:
    system_prompt = payload.system_prompt.strip() or (await get_prompt("chat.default_system")).render()
    return (await chat_manager.create(user.id, system_prompt)).summary()


async def chat_or_404(user_id: str, session_id: str):
    session = await chat_manager.get(user_id, session_id)
    if not session:
        raise HTTPException(404, "对话不存在")
    return session


@app.get("/api/chat/{session_id}")
async def get_chat_session(session_id: str, user: CurrentUser) -> dict:
    session = await chat_or_404(user.id, session_id)
    return {**session.summary(), "messages": session.messages}


@app.post("/api/chat/{session_id}/messages", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def post_chat_message(session_id: str, payload: ChatMessageCreate, user: CurrentUser) -> dict:
    session = await chat_or_404(user.id, session_id)
    try:
        last_seq = await chat_manager.post(session, payload.text.strip())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, "lastSeq": last_seq}


@app.post("/api/chat/{session_id}/interrupt")
async def interrupt_chat(session_id: str, user: CurrentUser) -> dict:
    await chat_or_404(user.id, session_id)
    await chat_manager.interrupt(session_id)
    return {"ok": True}


@app.delete("/api/chat/{session_id}")
async def delete_chat(session_id: str, user: CurrentUser) -> dict:
    if not await chat_manager.delete(user.id, session_id):
        raise HTTPException(404, "对话不存在")
    return {"ok": True}


@app.get("/api/chat/{session_id}/events")
async def chat_events(session_id: str, request: Request, user: CurrentUser, after: int = 0, db: AsyncSession = Depends(database_session)) -> StreamingResponse:
    await db.close()
    session = await chat_or_404(user.id, session_id)

    async def stream():
        cursor = after
        yield sse({"type": "hello", "session": session.summary()})
        while not await request.is_disconnected() and await stream_session_active(request, user.id):
            fresh = await chat_manager.events_after(user.id, session_id, cursor)
            if fresh:
                for event in fresh:
                    cursor = event["seq"]
                    yield sse({"type": "event", "event": event})
            else:
                yield sse({"type": "heartbeat", "ts": time.time()})
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
