from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from .generation_constraints import STORYBOARD_LINE_TIMEOUT_SECONDS

BACKEND_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BACKEND_DIR / "data"
RUNTIME_SECRETS_FILE = Path(os.getenv("RUNTIME_SECRETS_FILE", "/run/secrets/runtime_secrets"))


def _load_runtime_secrets() -> None:
    """Load root-mounted secrets into this process only; Docker metadata keeps empty placeholders."""
    if not RUNTIME_SECRETS_FILE.is_file():
        return
    for raw in RUNTIME_SECRETS_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() in {"APP_ENV", "DEPLOYMENT_TIER", "TLS_DOMAIN"}:
            continue  # Deployment identity comes from the orchestrator, independently of provider credentials.
        os.environ[key.strip()] = value.strip().strip('"').strip("'")


def _load_dotenv() -> None:
    path = BACKEND_DIR / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_runtime_secrets()
_load_dotenv()


def _read_provider_value(name: str) -> str:
    direct = os.getenv(name, "")
    if direct:
        return direct
    for path in (Path("/run/secrets/provider_config"), BACKEND_DIR / ".provider_config.py"):
        if not path.is_file():
            continue
        match = re.search(rf'^{re.escape(name)}\s*=\s*["\']([^"\']+)["\']', path.read_text(encoding="utf-8"), re.MULTILINE)
        if match:
            return match.group(1)
    return ""


SHARED_PROVIDER_KEY = _read_provider_value("AIGC_TOKEN")
SHARED_LLM_BASE_URL = _read_provider_value("CHAT_COMPLETIONS_BASE_URL") or "https://ai-aigc.fzyinghe.com/v1"
SHARED_LLM_MODEL = _read_provider_value("CHAT_DEFAULT_MODEL") or os.getenv("AIGC_CHAT_MODEL", "gpt-5.6-sol")
LLM_CHANNEL = os.getenv("LLM_CHANNEL", "all-in-one").strip().lower()
if LLM_CHANNEL not in {"", "yseeai", "toapis", "all-in-one"}:
    raise ValueError("LLM_CHANNEL 仅支持留空、yseeai、toapis 或 all-in-one")


def _resolve_llm_settings(shared_key: str, shared_base_url: str, shared_model: str) -> tuple[str, str, str]:
    if LLM_CHANNEL == "yseeai":
        # Text has its own credential and official endpoint; shared AIGC_TOKEN still serves domestic media.
        return (
            "https://ai-aigc.yseeai.com/v1",
            _read_provider_value("YSEEAI_LLM_API_KEY"),
            os.getenv("YSEEAI_LLM_MODEL") or os.getenv("AIGC_CHAT_MODEL") or "gpt-6.1-sol",
        )
    if LLM_CHANNEL == "toapis":
        return (
            os.getenv("TOAPIS_LLM_BASE_URL", "https://toapis.cn/v1").rstrip("/"),
            _read_provider_value("TOAPIS_LLM_API_KEY") or _read_provider_value("TOAPIS_API_KEY"),
            os.getenv("TOAPIS_LLM_MODEL") or os.getenv("AIGC_CHAT_MODEL") or "gpt-6.1-sol",
        )
    if LLM_CHANNEL == "all-in-one":
        return (
            os.getenv("ALL_IN_ONE_BASE_URL", "https://mg-test.epaipix.com").rstrip("/") + "/v1",
            os.getenv("ALL_IN_ONE_API_KEY", ""),
            os.getenv("ALL_IN_ONE_LLM_MODEL", "gemini-3.8-flash-all-in-one"),
        )
    if shared_key:
        return shared_base_url, shared_key, shared_model
    return (
        os.getenv("LLM_BASE_URL") or os.getenv("ANTHROPIC_BASE_URL", "https://api.openai.com/v1"),
        os.getenv("LLM_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN", ""),
        os.getenv("LLM_MODEL") or os.getenv("AIGC_CHAT_MODEL") or os.getenv("MODEL_ID", "gpt-4o-mini"),
    )


LLM_BASE_URL, LLM_API_KEY, LLM_MODEL = _resolve_llm_settings(SHARED_PROVIDER_KEY, SHARED_LLM_BASE_URL, SHARED_LLM_MODEL)
if LLM_CHANNEL in {"yseeai", "toapis", "all-in-one"} and not LLM_API_KEY:
    raise ValueError(f"LLM_CHANNEL={LLM_CHANNEL} 时必须配置对应渠道的文本 API Key")


@dataclass(frozen=True)
class Settings:
    @property
    def mock_video_enabled(self) -> bool:
        return os.environ.get("DEPLOYMENT_TIER") == "test"

    app_env: str = os.getenv("APP_ENV", "development").lower()
    host: str = os.getenv("APP_HOST", "127.0.0.1")
    port: int = int(os.getenv("APP_PORT", "8000"))
    cors_origins: tuple[str, ...] = tuple(value.strip() for value in os.getenv("APP_CORS_ORIGINS", "http://localhost:5173").split(",") if value.strip())
    database_url: str = os.getenv("DATABASE_URL") or (
        f"postgresql+asyncpg://{quote(os.getenv('POSTGRES_USER', 'mvagent'), safe='')}:{quote(os.getenv('POSTGRES_PASSWORD', 'mvagent'), safe='')}@"
        f"{os.getenv('POSTGRES_HOST', '127.0.0.1')}:{os.getenv('POSTGRES_PORT', '5433')}/{os.getenv('POSTGRES_DB', 'mvagent')}"
    )
    redis_url: str = os.getenv("REDIS_URL", "redis://127.0.0.1:6380/0")
    job_execution_mode: str = os.getenv("JOB_EXECUTION_MODE", "inline").lower()
    worker_poll_seconds: float = max(0.2, float(os.getenv("WORKER_POLL_SECONDS", "30")))
    video_create_qps: float = max(1.0, float(os.getenv("VIDEO_CREATE_QPS", "16")))
    video_total_slots: int = max(1, min(2000, int(os.getenv("VIDEO_TOTAL_SLOTS", "2000"))))
    video_model_slots: int = max(1, min(1000, int(os.getenv("VIDEO_MODEL_SLOTS", "1000"))))
    worker_stale_seconds: int = max(60, int(os.getenv("WORKER_STALE_SECONDS", "180")))
    jwt_secret: str = os.getenv("JWT_SECRET", "development-only-change-me-at-least-32-bytes")
    access_token_minutes: int = int(os.getenv("ACCESS_TOKEN_MINUTES", "15"))
    refresh_token_days: int = int(os.getenv("REFRESH_TOKEN_DAYS", "14"))
    agent_test_usernames: tuple[str, ...] = tuple(name.strip() for name in os.getenv("AGENT_TEST_USERNAMES", "").split(",") if name.strip())
    refresh_cookie_secure: bool = os.getenv("REFRESH_COOKIE_SECURE", "false").lower() == "true"
    login_rate_limit_attempts: int = max(3, int(os.getenv("LOGIN_RATE_LIMIT_ATTEMPTS", "8")))
    login_rate_limit_window_seconds: int = max(30, int(os.getenv("LOGIN_RATE_LIMIT_WINDOW_SECONDS", "300")))
    # 统一供应商 Secret 中的 Token、地址和模型必须成组使用，避免旧环境变量将
    # 共享 Token 误发到其他供应商。没有共享 Token 时才允许独立 LLM_* 覆盖。
    llm_base_url: str = LLM_BASE_URL
    llm_api_key: str = LLM_API_KEY
    llm_model: str = LLM_MODEL
    llm_channel: str = LLM_CHANNEL
    llm_failover_enabled: bool = os.getenv("LLM_FAILOVER_ENABLED", "false").lower() == "true"
    text_generation_concurrency: int = max(1, min(64, int(os.getenv("TEXT_GENERATION_CONCURRENCY", "8"))))
    all_in_one_base_url: str = os.getenv("ALL_IN_ONE_BASE_URL", "https://mg-test.epaipix.com").rstrip("/")
    all_in_one_api_key: str = os.getenv("ALL_IN_ONE_API_KEY", "")
    all_in_one_system_key: bool = os.getenv("ALL_IN_ONE_SYSTEM_KEY", "false").lower() == "true"
    general_outline_llm_model: str = os.getenv("GENERAL_OUTLINE_LLM_MODEL", "").strip() or (LLM_MODEL if LLM_CHANNEL in {"yseeai", "toapis", "all-in-one"} else "gpt-6-astra")
    llm_api_mode: str = os.getenv("LLM_API_MODE", "openai").lower()
    storyboard_generation_concurrency: int = max(1, min(200, int(os.getenv("STORYBOARD_GENERATION_CONCURRENCY", "64"))))
    storyboard_line_timeout_seconds: int = max(
        60,
        min(3600, int(os.getenv("STORYBOARD_LINE_TIMEOUT_SECONDS", str(STORYBOARD_LINE_TIMEOUT_SECONDS)))),
    )
    export_concurrency: int = max(1, min(5, int(os.getenv("EXPORT_CONCURRENCY", "5"))))
    export_per_user_queue_limit: int = max(1, min(100, int(os.getenv("EXPORT_PER_USER_QUEUE_LIMIT", "100"))))
    # 单个素材导出任务最多同时拉取 20 个源文件；下载过程按 1 MiB 分块落盘，不整文件驻留内存。
    export_download_concurrency: int = max(1, min(20, int(os.getenv("EXPORT_DOWNLOAD_CONCURRENCY", "20"))))
    export_upload_concurrency: int = max(1, min(8, int(os.getenv("EXPORT_UPLOAD_CONCURRENCY", "4"))))
    # TOS SDK 单分片请求默认约30秒超时；实测弱上传链路下16 MiB会在99%后失败。
    # 5 MiB让单分片保持在超时窗内，同时由task_num维持总体吞吐。
    export_temp_limit_mb: int = max(1, int(os.getenv("EXPORT_TEMP_LIMIT_MB", "16384")))
    export_temp_reserve_mb: int = max(1, int(os.getenv("EXPORT_TEMP_RESERVE_MB", "1024")))
    export_upload_part_size_mb: int = max(5, min(64, int(os.getenv("EXPORT_UPLOAD_PART_SIZE_MB", "5"))))
    tos_request_timeout_seconds: int = max(30, min(600, int(os.getenv("TOS_REQUEST_TIMEOUT_SECONDS", "180"))))
    tos_socket_timeout_seconds: int = max(30, min(600, int(os.getenv("TOS_SOCKET_TIMEOUT_SECONDS", "180"))))
    tos_max_retry_count: int = max(1, min(10, int(os.getenv("TOS_MAX_RETRY_COUNT", "5"))))
    # 默认只记录带 X-Test-Run-Id 头的测试流量；置 true 后全量请求入库（排查用，注意数据量）
    api_request_log_all: bool = os.getenv("API_REQUEST_LOG_ALL", "false").lower() == "true"
    daily_quota_timezone: str = os.getenv("DAILY_QUOTA_TIMEZONE", "Asia/Shanghai")
    daily_chat_limit: int = max(1, int(os.getenv("DAILY_CHAT_LIMIT", "1000")))
    daily_image_limit: int = max(1, int(os.getenv("DAILY_IMAGE_LIMIT", "1000")))
    daily_video_limit: int = max(1, int(os.getenv("DAILY_VIDEO_LIMIT", "1000")))
    # v2 将大纲限制为紧凑决策协议；设为 v1 可无迁移快速回滚旧提示词链路。
    outline_protocol_version: str = os.getenv("OUTLINE_PROTOCOL_VERSION", "v2").lower()
    image_generation_concurrency: int = max(1, min(1000, int(os.getenv("IMAGE_GENERATION_CONCURRENCY", "200"))))
    video_queue_limit_per_user: int = max(1, int(os.getenv("VIDEO_QUEUE_LIMIT_PER_USER", "10000")))
    # 图片/视频共用同一个上游账户并发池，避免两类各 200 时合计超发。
    provider_generation_worker_concurrency: int = max(1, min(200, int(os.getenv("PROVIDER_GENERATION_WORKER_CONCURRENCY", "200"))))
    image_result_processing_concurrency: int = max(1, min(100, int(os.getenv("IMAGE_RESULT_PROCESSING_CONCURRENCY", "40"))))
    video_result_processing_concurrency: int = max(1, min(100, int(os.getenv("VIDEO_RESULT_PROCESSING_CONCURRENCY", "20"))))
    image_api_base_url: str = os.getenv("IMAGE_API_BASE_URL", "https://api-aigc.fzyinghe.com")
    image_api_key: str = os.getenv("IMAGE_API_KEY") or SHARED_PROVIDER_KEY
    image_model: str = os.getenv("IMAGE_MODEL", "nano-banana-2.1-all-in-one")
    digital_human_image_model: str = os.getenv("DIGITAL_HUMAN_IMAGE_MODEL", "nano-banana-2.1-all-in-one")
    video_api_base_url: str = os.getenv("VIDEO_API_BASE_URL", "https://api-aigc.fzyinghe.com")
    video_api_key: str = os.getenv("VIDEO_API_KEY") or SHARED_PROVIDER_KEY
    video_model: str = os.getenv("VIDEO_MODEL", "doubao-seedance-2.0-all-in-one")
    yseeai_api_base_url: str = os.getenv("YSEEAI_API_BASE_URL", "https://api-aigc.yseeai.com").rstrip("/")
    yseeai_api_key: str = _read_provider_value("YSEEAI_API_KEY")
    toapis_api_base_url: str = os.getenv("TOAPIS_API_BASE_URL", "https://toapis.cn").rstrip("/")
    toapis_api_key: str = _read_provider_value("TOAPIS_API_KEY")
    # 虚拟资产（真人人脸素材）注册用的分组；资产创建后返回 asset:// 链接，生成视频时
    # 传 asset:// 引用可绕过上游对真实人物的直接检测（原始 TOS 路径保留用于展示）
    # V3 素材组（POST /v3/asset-groups 创建，按 API Key 所属账户隔离）
    aigc_asset_group_id: str = os.getenv("AIGC_ASSET_GROUP_ID", "group-20260817142427-1cfe75")
    business_api_key: str = os.getenv("BUSINESS_API_KEY", "")
    business_user_id: str = os.getenv("BUSINESS_USER_ID", "")
    business_balance_url: str = os.getenv("BUSINESS_BALANCE_URL", "https://api-aigc.fzyinghe.com/business/reconcile/balance")
    business_tokens_list_url: str = os.getenv("BUSINESS_TOKENS_LIST_URL", "https://api-aigc.fzyinghe.com/business/tokens/list")
    business_balance_timeout: float = float(os.getenv("BUSINESS_BALANCE_TIMEOUT", "10"))
    business_balance_cache_seconds: int = max(5, int(os.getenv("BUSINESS_BALANCE_CACHE_SECONDS", "60")))
    balance_force_coalesce_seconds: int = max(0, int(os.getenv("BALANCE_FORCE_COALESCE_SECONDS", "10")))
    business_key_quota_cache_seconds: int = max(30, int(os.getenv("BUSINESS_KEY_QUOTA_CACHE_SECONDS", "300")))
    business_key_quota_stale_seconds: int = max(30, int(os.getenv("BUSINESS_KEY_QUOTA_STALE_SECONDS", "900")))
    business_rate_limit_cooldown_seconds: int = max(60, int(os.getenv("BUSINESS_RATE_LIMIT_COOLDOWN_SECONDS", "60")))
    # 供应商公布上限为 60 次/分钟；应用只使用 45 次，给人工排查和供应商口径偏差留余量。
    business_api_rate_limit_per_minute: int = max(1, min(55, int(os.getenv("BUSINESS_API_RATE_LIMIT_PER_MINUTE", "45"))))
    storage_backend: str = os.getenv("STORAGE_BACKEND", "tos").lower()
    oss_region: str = os.getenv("OSS_REGION", "cn-shenzhen")
    oss_bucket: str = os.getenv("OSS_BUCKET", "")
    oss_access_key_id: str = os.getenv("OSS_ACCESS_KEY_ID", "")
    oss_access_key_secret: str = os.getenv("OSS_ACCESS_KEY_SECRET", "")
    oss_prefix: str = os.getenv("OSS_PREFIX", f"mv/{os.getenv('DEPLOYMENT_TIER') or 'test'}/media").strip("/")
    tos_endpoint: str = os.getenv("TOS_ENDPOINT", "")
    tos_region: str = os.getenv("TOS_REGION", "")
    tos_access_key: str = os.getenv("TOS_ACCESS_KEY_ID", "")
    tos_secret_key: str = os.getenv("TOS_SECRET_ACCESS_KEY", "")
    tos_reference_bucket: str = os.getenv("TOS_REFERENCE_BUCKET", "")
    tos_video_bucket: str = os.getenv("TOS_VIDEO_ARCHIVE_BUCKET", "")
    tos_reference_prefix: str = os.getenv("TOS_REFERENCE_PREFIX", "mv/production/references" if os.getenv("APP_ENV") == "production" else "mv/test/references").strip("/")
    tos_video_prefix: str = os.getenv("TOS_VIDEO_ARCHIVE_PREFIX", "mv/production/videos" if os.getenv("APP_ENV") == "production" else "mv/test/videos").strip("/")
    tos_public_domain: str = os.getenv("TOS_PUBLIC_BUCKET_DOMAIN", "").replace("https://", "").replace("http://", "").strip("/")
    # RunningHub 云端 ComfyUI 工作流（管理后台测试页用）；key 只放后端，不回显前端
    runninghub_api_key: str = os.getenv("RUNNINGHUB_API_KEY", "")
    runninghub_base_url: str = os.getenv("RUNNINGHUB_BASE_URL", "https://www.runninghub.cn/openapi/v2").rstrip("/")
    runninghub_workflow_id: str = os.getenv("RUNNINGHUB_WORKFLOW_ID", "2084514856253874178")
    runninghub_timeout: float = float(os.getenv("RUNNINGHUB_TIMEOUT", "60"))
    # 管理后台多参考提示词优化；密钥仅由后端环境注入，禁止下发浏览器。
    prompt_optimizer_gemini_base_url: str = os.getenv("PROMPT_OPTIMIZER_GEMINI_BASE_URL", "https://api.ommapi.top/v1").rstrip("/")
    prompt_optimizer_gemini_api_key: str = os.getenv("PROMPT_OPTIMIZER_GEMINI_API_KEY", "")
    prompt_optimizer_gemini_model: str = os.getenv("PROMPT_OPTIMIZER_GEMINI_MODEL", "gemini-3.7-flash")
    prompt_optimizer_minimax_base_url: str = os.getenv("PROMPT_OPTIMIZER_MINIMAX_BASE_URL", "https://api.minimaxi.com").rstrip("/")
    prompt_optimizer_minimax_api_key: str = os.getenv("PROMPT_OPTIMIZER_MINIMAX_API_KEY", "")
    prompt_optimizer_minimax_model: str = os.getenv("PROMPT_OPTIMIZER_MINIMAX_MODEL", "MiniMax-H3")
    prompt_optimizer_timeout: float = float(os.getenv("PROMPT_OPTIMIZER_TIMEOUT", "300"))
    # Kling V3 Omni 视频模型（管理后台测试页）；默认复用英和 AIGC 网关，可用 KLING_* 覆盖
    kling_api_base_url: str = (os.getenv("KLING_API_BASE_URL") or video_api_base_url).rstrip("/")
    kling_api_key: str = os.getenv("KLING_API_KEY") or video_api_key
    kling_model: str = os.getenv("KLING_MODEL", "kling-v3-omni")
    kling_timeout: float = float(os.getenv("KLING_TIMEOUT", "60"))
    # 服务器监控：自然月仅统计默认公网出口网卡的发送字节，1 GiB = 1024^3 bytes。
    server_traffic_quota_gib: int = max(1, int(os.getenv("SERVER_TRAFFIC_QUOTA_GIB", "300")))
    server_monitor_timezone: str = os.getenv("SERVER_MONITOR_TIMEZONE", "Asia/Shanghai")
    server_metric_retention_days: int = max(7, int(os.getenv("SERVER_METRIC_RETENTION_DAYS", "35")))


settings = Settings()


def validate_runtime_security() -> None:
    if settings.app_env == "production" and settings.jwt_secret == "development-only-change-me-at-least-32-bytes":
        raise RuntimeError("生产环境禁止使用默认 JWT_SECRET")
    if len(settings.jwt_secret.encode()) < 32:
        raise RuntimeError("JWT_SECRET 至少需要 32 字节")
    if "*" in settings.cors_origins:
        raise RuntimeError("启用凭证时 APP_CORS_ORIGINS 禁止使用通配符")
    if settings.app_env == "production":
        tier = os.environ.get("DEPLOYMENT_TIER")
        domains = {"production": ("mv.epaipix.com", "mg.epaipix.com"), "test": ("mv-test.epaipix.com", "mg-test.epaipix.com")}
        if tier not in domains:
            raise RuntimeError("服务器必须明确配置 DEPLOYMENT_TIER")
        domain, platform = domains[tier]
        if os.environ.get("TLS_DOMAIN") != domain or settings.all_in_one_base_url != f"https://{platform}" or settings.llm_base_url != f"https://{platform}/v1":
            raise RuntimeError("应用域名或平台 HTTPS 地址与 DEPLOYMENT_TIER 不匹配")
        if settings.storage_backend == "oss" and (
            not re.fullmatch(rf"mv/{tier}/media(?:/users/u-[a-f0-9]{{32}})?", settings.oss_prefix)
            or not all((settings.oss_bucket, settings.oss_access_key_id, settings.oss_access_key_secret))
        ):
            raise RuntimeError("OSS 写入配置或环境目录无效")
        if (settings.tos_reference_prefix, settings.tos_video_prefix) != (f"mv/{tier}/references", f"mv/{tier}/videos"):
            raise RuntimeError("媒体存储目录与 DEPLOYMENT_TIER 不匹配")
        if not settings.refresh_cookie_secure:
            raise RuntimeError("生产环境必须启用 HTTPS 和 REFRESH_COOKIE_SECURE=true")
        if settings.llm_channel != "all-in-one" or not all(model.endswith("-all-in-one") for model in (settings.llm_model, settings.general_outline_llm_model)):
            raise RuntimeError("生产环境仅允许 All in one 文本模型")
        if os.getenv("MODEL_GATEWAY_URL", ""):
            raise RuntimeError("生产环境已统一使用 All in one，不再使用旧模型网关")
        if not RUNTIME_SECRETS_FILE.is_file():
            raise RuntimeError("生产环境必须挂载 /run/secrets/runtime_secrets")
        mode = RUNTIME_SECRETS_FILE.stat().st_mode & 0o777
        if mode & 0o077:
            raise RuntimeError("runtime_secrets 权限必须为 600 或更严格")


DATA_DIR.mkdir(parents=True, exist_ok=True)
