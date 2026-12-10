from __future__ import annotations

import hashlib
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import (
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
    user_public,
    verify_password,
)
from app.balance import query_all_in_one_credits, query_provider_balances
from app.config import settings
from app.database import database_session
from app.models import UserModel
from app.rbac import is_super_admin
from app.redis_store import release_login_attempt, reserve_login_attempt
from app.schemas import LoginCreate, PasswordChange

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/api/account/balance")
async def account_balance(_user: CurrentUser, force: bool = False) -> dict:
    return await query_provider_balances(force=force)


@router.get("/api/account/all-in-one-credits")
async def all_in_one_credits(user: CurrentUser, force: bool = False, db: AsyncSession = Depends(database_session)) -> dict:
    detailed = is_super_admin(user)
    await db.close()
    credits = await query_all_in_one_credits(force=force)
    if detailed or not credits["available"]:
        return credits
    return {key: credits[key] for key in ("available", "remaining", "remainingDisplay", "updatedAt")}


@router.post("/api/auth/login")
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


@router.post("/api/auth/refresh")
async def auth_refresh(request: Request, response: Response, refresh: Annotated[str | None, Depends(refresh_cookie_value)], db: AsyncSession = Depends(database_session)) -> dict:
    tokens = await rotate_refresh(refresh, request, response, db)
    if not tokens:
        clear_refresh_cookie(response)
        raise HTTPException(401, "刷新凭证无效或已过期")
    return tokens


@router.post("/api/auth/logout")
async def auth_logout(response: Response, credentials: LogoutCredentials, refresh: Annotated[str | None, Depends(refresh_cookie_value)]) -> dict:
    await revoke_refresh(refresh, credentials)
    clear_refresh_cookie(response)
    return {"ok": True}


@router.get("/api/auth/me")
async def auth_me(user: CurrentUser) -> dict:
    return user_public(user)


@router.post("/api/auth/change-password")
async def change_password(
    payload: PasswordChange,
    request: Request,
    response: Response,
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
) -> dict:
    user = await db.scalar(
        select(UserModel).where(UserModel.id == user.id, UserModel.deleted_at.is_(None), UserModel.status == "active").with_for_update().execution_options(populate_existing=True)
    )
    if not user or user.auth_version != request.state.auth_version:
        raise HTTPException(401, "登录凭证已失效")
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
