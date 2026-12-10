from __future__ import annotations

from datetime import timedelta
from functools import lru_cache

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from starlette.routing import compile_path

from app.admin_routes.audit import iso
from app.auth import CurrentUser
from app.database import database_session
from app.latency import p95_of_sorted
from app.models import AdminOperationLogModel, ApiRequestLogModel, LlmCallLogModel, utcnow
from app.rbac import require_super_admin

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/audit-logs")
async def audits(
    user: CurrentUser,
    limit: int = 100,
    offset: int = 0,
    db: AsyncSession = Depends(database_session),
):
    """操作审计列表：offset 分页，limit 上限 300，防止全量拉取拖垮数据库。"""
    require_super_admin(user)
    limit, offset = max(1, min(limit, 300)), max(0, offset)
    conditions = [AdminOperationLogModel.deleted_at.is_(None)]
    total = (await db.execute(select(func.count()).select_from(AdminOperationLogModel).where(*conditions))).scalar_one()
    rows = (
        await db.execute(
            select(AdminOperationLogModel)
            .options(
                load_only(
                    AdminOperationLogModel.id,
                    AdminOperationLogModel.admin_user_id,
                    AdminOperationLogModel.action,
                    AdminOperationLogModel.target_type,
                    AdminOperationLogModel.target_id,
                    AdminOperationLogModel.created_at,
                )
            )
            .where(*conditions)
            .order_by(AdminOperationLogModel.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars()
    return {
        "total": total,
        "items": [
            {
                "id": x.id,
                "adminUserId": x.admin_user_id,
                "action": x.action,
                "targetType": x.target_type,
                "targetId": x.target_id,
                "createdAt": iso(x.created_at),
            }
            for x in rows
        ],
    }


def _llm_call_summary(x: LlmCallLogModel) -> dict:
    return {
        "id": x.id,
        "operation": x.operation,
        "model": x.model,
        "status": x.status,
        "error": x.error,
        "durationMs": x.duration_ms,
        "inputTokens": x.input_tokens,
        "outputTokens": x.output_tokens,
        "cachedInputTokens": x.cached_input_tokens,
        "totalTokens": x.total_tokens,
        "requestId": x.request_id,
        "userId": x.user_id,
        "projectId": x.project_id,
        "projectTaskId": x.project_task_id,
        "storyboardLineId": x.storyboard_line_id,
        "generationJobId": x.generation_job_id,
        "promptKey": x.prompt_key,
        "promptVersion": x.prompt_version,
        "generationOrigin": x.generation_origin,
        "agentName": x.agent_name,
        "agentRunId": x.agent_run_id,
        "testRunId": x.test_run_id,
        "createdAt": iso(x.created_at),
    }


@router.get("/llm-calls")
async def llm_calls(
    user: CurrentUser,
    projectTaskId: str | None = None,
    storyboardLineId: str | None = None,
    operation: str | None = None,
    status: str | None = None,
    requestId: str | None = None,
    origin: str | None = None,
    agentRunId: str | None = None,
    limit: int = 50,
    offset: int = 0,
    db: AsyncSession = Depends(database_session),
):
    """分镜 LLM 调用留痕列表（不含请求/返回原文，详情走 /llm-calls/{id}）。"""
    require_super_admin(user)
    limit, offset = max(1, min(limit, 200)), max(0, offset)
    conditions = [LlmCallLogModel.deleted_at.is_(None)]
    if origin:
        conditions.append(LlmCallLogModel.generation_origin == origin)
    if agentRunId:
        conditions.append(LlmCallLogModel.agent_run_id == agentRunId)
    if projectTaskId:
        conditions.append(LlmCallLogModel.project_task_id == projectTaskId)
    if storyboardLineId:
        conditions.append(LlmCallLogModel.storyboard_line_id == storyboardLineId)
    if operation:
        conditions.append(LlmCallLogModel.operation == operation)
    if status:
        conditions.append(LlmCallLogModel.status == status)
    if requestId:
        conditions.append(LlmCallLogModel.request_id == requestId)
    total = (await db.execute(select(func.count()).select_from(LlmCallLogModel).where(*conditions))).scalar_one()
    rows = (
        await db.execute(
            select(LlmCallLogModel)
            .options(
                load_only(
                    LlmCallLogModel.id,
                    LlmCallLogModel.operation,
                    LlmCallLogModel.model,
                    LlmCallLogModel.status,
                    LlmCallLogModel.error,
                    LlmCallLogModel.duration_ms,
                    LlmCallLogModel.input_tokens,
                    LlmCallLogModel.output_tokens,
                    LlmCallLogModel.cached_input_tokens,
                    LlmCallLogModel.total_tokens,
                    LlmCallLogModel.request_id,
                    LlmCallLogModel.user_id,
                    LlmCallLogModel.project_id,
                    LlmCallLogModel.project_task_id,
                    LlmCallLogModel.storyboard_line_id,
                    LlmCallLogModel.generation_job_id,
                    LlmCallLogModel.prompt_key,
                    LlmCallLogModel.prompt_version,
                    LlmCallLogModel.generation_origin,
                    LlmCallLogModel.agent_name,
                    LlmCallLogModel.agent_run_id,
                    LlmCallLogModel.test_run_id,
                    LlmCallLogModel.created_at,
                )
            )
            .where(*conditions)
            .order_by(LlmCallLogModel.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars()
    return {"total": total, "items": [_llm_call_summary(x) for x in rows]}


@router.get("/llm-calls/{log_id}")
async def llm_call_detail(log_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    """单条 LLM 调用的全量详情：含请求消息快照与返回原文。"""
    require_super_admin(user)
    item = await db.get(LlmCallLogModel, log_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "调用记录不存在")
    return {**_llm_call_summary(item), "provider": item.provider, "requestMessages": item.request_messages or [], "responseText": item.response_text or ""}


def _request_log_summary(x: ApiRequestLogModel) -> dict:
    return {
        "id": x.id,
        "runId": x.run_id,
        "method": x.method,
        "path": x.path,
        "queryString": x.query_string,
        "statusCode": x.status_code,
        "durationMs": x.duration_ms,
        "userId": x.user_id,
        "clientIp": x.client_ip,
        "createdAt": iso(x.created_at),
    }


@router.get("/request-logs/runs")
async def request_log_runs(user: CurrentUser, db: AsyncSession = Depends(database_session)):
    """测试批次列表：每个批次对应一次全量测试，附耗时统计。"""
    require_super_admin(user)
    rows = (
        await db.execute(
            select(
                ApiRequestLogModel.run_id,
                func.count().label("requests"),
                func.avg(ApiRequestLogModel.duration_ms).label("avg_ms"),
                func.max(ApiRequestLogModel.duration_ms).label("max_ms"),
                func.min(ApiRequestLogModel.created_at).label("started_at"),
                func.max(ApiRequestLogModel.created_at).label("finished_at"),
                func.sum(case((ApiRequestLogModel.status_code >= 500, 1), else_=0)).label("errors"),
            )
            .where(ApiRequestLogModel.deleted_at.is_(None), ApiRequestLogModel.run_id != "")
            .group_by(ApiRequestLogModel.run_id)
            .order_by(func.max(ApiRequestLogModel.created_at).desc())
            .limit(50)
        )
    ).all()
    return [
        {
            "runId": row.run_id,
            "requests": row.requests,
            "avgMs": round(row.avg_ms or 0),
            "maxMs": row.max_ms or 0,
            "errors": row.errors or 0,
            "startedAt": iso(row.started_at),
            "finishedAt": iso(row.finished_at),
        }
        for row in rows
    ]


@router.get("/request-logs")
async def request_logs(
    user: CurrentUser,
    runId: str | None = None,
    path: str | None = None,
    method: str | None = None,
    status: int | None = None,
    minMs: int | None = None,
    orderBy: str = "created",
    limit: int = 100,
    offset: int = 0,
    db: AsyncSession = Depends(database_session),
):
    """API 请求耗时列表（不含输入输出原文，详情走 /request-logs/{id}）。

    minMs=仅返回耗时不低于该值的请求；orderBy=duration 时按耗时倒序（慢请求 TOP）。
    """
    require_super_admin(user)
    limit, offset = max(1, min(limit, 200)), max(0, offset)
    conditions = [ApiRequestLogModel.deleted_at.is_(None)]
    if runId:
        conditions.append(ApiRequestLogModel.run_id == runId)
    if path:
        conditions.append(ApiRequestLogModel.path.contains(path))
    if method:
        conditions.append(ApiRequestLogModel.method == method.upper())
    if status:
        conditions.append(ApiRequestLogModel.status_code == status)
    if minMs is not None:
        conditions.append(ApiRequestLogModel.duration_ms >= max(0, minMs))
    order_by_clause = (ApiRequestLogModel.duration_ms.desc(), ApiRequestLogModel.created_at.desc()) if orderBy == "duration" else (ApiRequestLogModel.created_at.desc(),)
    total = (await db.execute(select(func.count()).select_from(ApiRequestLogModel).where(*conditions))).scalar_one()
    rows = (
        await db.execute(
            select(ApiRequestLogModel)
            .options(
                load_only(
                    ApiRequestLogModel.id,
                    ApiRequestLogModel.run_id,
                    ApiRequestLogModel.method,
                    ApiRequestLogModel.path,
                    ApiRequestLogModel.query_string,
                    ApiRequestLogModel.status_code,
                    ApiRequestLogModel.duration_ms,
                    ApiRequestLogModel.user_id,
                    ApiRequestLogModel.client_ip,
                    ApiRequestLogModel.created_at,
                )
            )
            .where(*conditions)
            .order_by(*order_by_clause)
            .limit(limit)
            .offset(offset)
        )
    ).scalars()
    return {"total": total, "items": [_request_log_summary(x) for x in rows]}


SUMMARY_SAMPLE_LIMIT = 20_000


@lru_cache(maxsize=8)
def _historic_routes(paths: tuple[str, ...]):
    return [(compile_path(path)[0], path) for path in paths if "{" in path]


@router.get("/request-logs/summary")
async def request_log_summary(
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
    includeCoverage: bool = False,
    hours: int = 24,
    minCount: int = 3,
    limit: int = 50,
):
    """按 path+method 聚合正式流量（run_id 为空）的耗时分布：count/avg/p95/max。

    直接回答「哪个接口慢」：按 max 倒序取 TOP；p95 精确计算识别偶发慢请求
    与稳定慢接口。跨方言实现（p95 在 Python 计算，不依赖 PostgreSQL
    percentile_cont，测试库 SQLite 同样可用）。
    """
    require_super_admin(user)
    hours = max(1, min(hours, 168))
    limit = max(1, min(limit, 100))
    since = utcnow() - timedelta(hours=hours)
    # 取时间窗口内最近 2 万条正式流量的耗时明细（防止极端流量下内存膨胀），
    # 在 Python 中按 path+method 分桶计算 count/avg/p95/max
    rows = (
        await db.execute(
            select(
                func.coalesce(ApiRequestLogModel.route_template, ApiRequestLogModel.path),
                ApiRequestLogModel.route_template.is_(None),
                ApiRequestLogModel.created_at,
                ApiRequestLogModel.method,
                ApiRequestLogModel.duration_ms,
            )
            .where(
                ApiRequestLogModel.deleted_at.is_(None),
                ApiRequestLogModel.created_at >= since,
                ApiRequestLogModel.run_id == "",
            )
            .order_by(ApiRequestLogModel.created_at.desc(), ApiRequestLogModel.id.desc())
            .limit(SUMMARY_SAMPLE_LIMIT + 1)
        )
    ).all()
    buckets: dict[tuple[str, str], list[int]] = {}
    truncated = len(rows) > SUMMARY_SAMPLE_LIMIT
    rows = rows[:SUMMARY_SAMPLE_LIMIT]
    routes_by_method = {}
    for path, historic, _, method, duration_ms in rows:
        if historic:
            if method not in routes_by_method:
                paths = tuple(p for p, operations in request.app.openapi()["paths"].items() if method.lower() in operations)
                routes_by_method[method] = _historic_routes(paths), set(paths)
            patterns, exact = routes_by_method[method]
            if path not in exact:
                path = next((template for regex, template in patterns if regex.fullmatch(path)), path)
        buckets.setdefault((path, method), []).append(duration_ms)
    summary = []
    for (path, method), durations in buckets.items():
        if len(durations) < minCount:
            continue
        durations.sort()
        summary.append(
            {
                "path": path,
                "method": method,
                "count": len(durations),
                "avgMs": round(sum(durations) / len(durations)),
                "p95Ms": p95_of_sorted(durations),
                "maxMs": durations[-1],
            }
        )
    summary.sort(key=lambda row: row["maxMs"], reverse=True)
    items = summary[:limit]
    if not includeCoverage:
        return items
    return {"items": items, "sampleCount": len(rows), "truncated": truncated, "oldestAt": iso(rows[-1][2]) if rows else None, "newestAt": iso(rows[0][2]) if rows else None}


@router.get("/request-logs/{log_id}")
async def request_log_detail(log_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    """单条请求的全量详情：含脱敏后的输入参数与输出原文。"""
    require_super_admin(user)
    item = await db.get(ApiRequestLogModel, log_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "请求日志不存在")
    return {**_request_log_summary(item), "requestPayload": item.request_payload or {}, "responseBody": item.response_body or {}}
