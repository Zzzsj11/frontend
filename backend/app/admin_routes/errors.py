from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.database import database_session
from app.error_logging import diagnostic_message
from app.models import ApiErrorLogModel, utcnow
from app.rbac import require_super_admin

router = APIRouter(prefix="/api")


def error_summary(item) -> dict:
    return {
        "id": item.id,
        "errorCode": item.error_code,
        "method": item.method,
        "path": item.path,
        "statusCode": item.status_code,
        "errorType": item.error_type,
        "message": diagnostic_message(item.status_code, item.error_type),
        "createdAt": item.created_at.isoformat(),
    }


@router.get("/admin/api-errors")
async def list_api_errors(
    user: CurrentUser,
    limit: int = 100,
    offset: int = 0,
    db: AsyncSession = Depends(database_session),
) -> dict:
    require_super_admin(user)
    limit = min(500, max(1, limit))
    offset = max(0, offset)
    conditions = [ApiErrorLogModel.deleted_at.is_(None)]
    total = (await db.execute(select(func.count()).select_from(ApiErrorLogModel).where(*conditions))).scalar_one()
    model = ApiErrorLogModel
    query = (
        select(model.id, model.error_code, model.method, model.path, model.status_code, model.error_type, model.created_at)
        .where(*conditions)
        .order_by(model.created_at.desc(), model.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return {"total": total, "items": [error_summary(item) for item in await db.execute(query)]}


@router.get("/admin/api-errors/{error_id}")
async def api_error_detail(error_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    require_super_admin(user)
    item = await db.scalar(select(ApiErrorLogModel).where(ApiErrorLogModel.id == error_id, ApiErrorLogModel.deleted_at.is_(None)))
    if not item:
        raise HTTPException(404, "错误日志不存在")
    return {
        **error_summary(item),
        "message": item.message,
        "userId": item.user_id,
        "queryString": item.query_string,
        "requestPayload": item.request_payload,
        "traceback": item.traceback,
        "clientIp": item.client_ip,
        "userAgent": item.user_agent,
    }


@router.delete("/admin/api-errors/{error_id}")
async def delete_api_error(error_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    require_super_admin(user)
    item = await db.get(ApiErrorLogModel, error_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "错误日志不存在")
    item.deleted_at = utcnow()
    await db.commit()
    return {"ok": True}
