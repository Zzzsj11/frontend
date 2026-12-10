from __future__ import annotations

import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_routes.audit import audit, iso
from app.auth import CurrentUser
from app.config import settings
from app.database import database_session
from app.models import ApiErrorLogModel, DigitalHumanModel, GenerationJobModel, ProjectModel, ServerMaintenanceRunModel, TokenUsageModel, UserModel, WorkerInstanceModel, utcnow
from app.rbac import require_super_admin
from app.server_monitoring import monitoring_summary

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/dashboard")
async def dashboard(user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)

    async def count(model, *where):
        return (await db.execute(select(func.count()).select_from(model).where(model.deleted_at.is_(None), *where))).scalar_one()

    usage = (
        await db.execute(
            select(
                func.coalesce(func.sum(TokenUsageModel.input_tokens), 0),
                func.coalesce(func.sum(TokenUsageModel.output_tokens), 0),
                func.coalesce(func.sum(TokenUsageModel.total_tokens), 0),
            ).where(TokenUsageModel.deleted_at.is_(None))
        )
    ).one()
    statuses = dict((await db.execute(select(GenerationJobModel.status, func.count()).where(GenerationJobModel.deleted_at.is_(None)).group_by(GenerationJobModel.status))).all())
    return {
        "users": await count(UserModel),
        "projects": await count(ProjectModel),
        "jobs": await count(GenerationJobModel),
        "systemHumans": await count(DigitalHumanModel, DigitalHumanModel.scope == "system"),
        "errors": await count(ApiErrorLogModel),
        "usage": {"inputTokens": usage[0], "outputTokens": usage[1], "totalTokens": usage[2]},
        "jobStatuses": statuses,
    }


@router.get("/server-monitoring")
async def server_monitoring(user: CurrentUser, hours: int = 24, db: AsyncSession = Depends(database_session), compact: bool = False):
    require_super_admin(user)
    result = await monitoring_summary(db, hours, compact=compact)
    runs = list(
        (await db.execute(select(ServerMaintenanceRunModel).where(ServerMaintenanceRunModel.deleted_at.is_(None)).order_by(ServerMaintenanceRunModel.created_at.desc()).limit(20)))
        .scalars()
        .all()
    )
    result["maintenanceRuns"] = [
        {"id": x.id, "action": x.action, "trigger": x.trigger, "dryRun": x.dry_run, "status": x.status, "summary": x.summary, "details": x.details, "createdAt": iso(x.created_at)}
        for x in runs
    ]
    workers = list(
        (await db.execute(select(WorkerInstanceModel).where(WorkerInstanceModel.deleted_at.is_(None)).order_by(WorkerInstanceModel.started_at.desc()).limit(20))).scalars().all()
    )
    stale_before = utcnow() - timedelta(seconds=settings.worker_stale_seconds * 2)
    result["workers"] = [
        {
            "id": item.id,
            "version": item.version,
            "kinds": item.kinds,
            "providers": item.providers,
            "status": "offline" if item.status in {"running", "draining"} and item.last_heartbeat_at < stale_before else item.status,
            "activeJobs": item.active_job_count,
            "startedAt": iso(item.started_at),
            "lastHeartbeatAt": iso(item.last_heartbeat_at),
            "drainingAt": iso(item.draining_at),
        }
        for item in workers
    ]
    return result


class ServerMaintenanceDryRunIn(BaseModel):
    action: str = Field(pattern="^(cleanup_temp_files|cleanup_dangling_images|rotate_logs)$")


@router.post("/server-monitoring/maintenance/dry-run", status_code=201)
async def server_maintenance_dry_run(payload: ServerMaintenanceDryRunIn, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    """只生成白名单维护方案并审计；第一阶段不在 Web 进程执行宿主机删除。"""
    require_super_admin(user)
    labels = {
        "cleanup_temp_files": "扫描专用临时目录中超过 24 小时且已完成任务的文件",
        "cleanup_dangling_images": "扫描 dangling 镜像，保留当前及上一发布版本",
        "rotate_logs": "扫描超过轮转阈值的应用与维护日志",
    }
    item = ServerMaintenanceRunModel(
        id=f"maintenance-{uuid.uuid4().hex}",
        requested_by=user.id,
        source="primary",
        action=payload.action,
        trigger="manual",
        dry_run=True,
        status="completed",
        summary=f"DRY-RUN：{labels[payload.action]}",
        details={"executed": False, "safety": "allowlist-only", "requiresManualExecution": True},
    )
    db.add(item)
    await audit(db, request, user, "server_maintenance.dry_run", "server_maintenance", item.id, None, {"action": payload.action})
    await db.commit()
    return {"id": item.id, "status": item.status, "dryRun": True, "summary": item.summary, "details": item.details}


@router.get("/projects")
async def projects(
    user: CurrentUser,
    limit: int = 100,
    offset: int = 0,
    db: AsyncSession = Depends(database_session),
):
    """项目列表：offset 分页，limit 上限 300，防止全量拉取拖垮数据库。"""
    require_super_admin(user)
    limit, offset = max(1, min(limit, 300)), max(0, offset)
    conditions = [ProjectModel.deleted_at.is_(None)]
    total = (await db.execute(select(func.count()).select_from(ProjectModel).where(*conditions))).scalar_one()
    rows = (
        await db.execute(
            select(ProjectModel, UserModel.username)
            .join(UserModel, UserModel.id == ProjectModel.user_id)
            .where(*conditions)
            .order_by(ProjectModel.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return {
        "total": total,
        "items": [{"id": p.id, "name": p.name, "username": u, "status": p.status, "createdAt": iso(p.created_at)} for p, u in rows],
    }
