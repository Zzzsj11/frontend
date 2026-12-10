from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.admin import public_router as model_options_router
from app.admin import router as admin_router
from app.agent_attribution import agent_attribution_middleware
from app.api.accounts import router as account_router
from app.api.ass_import import router as ass_import_router
from app.api.chat_sessions import router as chat_router
from app.api.generation_queries import router as generation_router
from app.api.health import router as health_router
from app.api.images import router as image_router
from app.api.uploads import router as upload_router
from app.api.videos import router as video_router
from app.config import settings, validate_runtime_security
from app.creative import router as creative_router
from app.database import close_database, init_database
from app.domain import router as domain_router
from app.error_logging import diagnostic_message, expire_client_errors, record_api_error, request_payload
from app.export_notifications import export_notifications
from app.generation_preferences import router as generation_preferences_router
from app.image_download import router as image_download_router
from app.jobs import jobs
from app.media_providers.recovery import resume_generation
from app.mv_export import router as mv_export_router
from app.project_progress import router as project_progress_router
from app.redis_store import close_redis
from app.request_logging import RequestLogMiddleware
from app.seed import seed_system_data
from app.storyboards.recovery import recover_stale_storyboard_generation
from app.task_video_model import router as task_video_model_router

logger = logging.getLogger(__name__)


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
        await export_notifications.close()
        await close_database()


app = FastAPI(title="MV Agent API", version="0.3.0", lifespan=lifespan)


app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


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
app.include_router(project_progress_router)
app.include_router(health_router)
app.include_router(account_router)
app.include_router(upload_router)
app.include_router(ass_import_router)
app.include_router(image_router)
app.include_router(video_router)
app.include_router(generation_router)
app.include_router(chat_router)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    detail = str(exc.detail)
    error_code = await record_api_error(request, status_code=exc.status_code, error_type=type(exc).__name__, message=diagnostic_message(exc.status_code, type(exc).__name__))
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
    error_code = await record_api_error(
        request, status_code=422, error_type=type(exc).__name__, message=f"请求参数校验失败（{len(exc.errors())} 项）", payload=await request_payload(request)
    )
    return JSONResponse(status_code=422, content={"detail": message, "errorCode": error_code}, background=getattr(request.state, "client_error_write", None))


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error_code = await record_api_error(request, status_code=500, error_type=type(exc).__name__, message=type(exc).__name__, exc=exc)
    return JSONResponse(status_code=500, content={"detail": "服务器内部错误", "errorCode": error_code})
