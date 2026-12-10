from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.auth import CurrentUser, hash_password, password_work, revoke_all_refresh_tokens, user_public
from app.config import settings
from app.database import database_session
from app.models import (
    AdminOperationLogModel,
    AdminRoleModel,
    ChatMessageModel,
    ChatSessionModel,
    DigitalHumanModel,
    DigitalHumanStyleModel,
    GenerationJobModel,
    MaterialExportModel,
    ProjectAudioAssetModel,
    ProjectModel,
    ProjectTaskModel,
    RefreshTokenModel,
    UserAdminRoleModel,
    UserModel,
    utcnow,
)
from app.project_access import uid
from app.rbac import attach_admin_access, attach_admin_access_many, require_super_admin
from app.schemas import UserAdminRoleUpdate, UserCreate, UserUpdate
from app.workspace.project_records import soft_delete_task_tree

router = APIRouter(prefix="/api")


@router.get("/admin/users")
async def list_users(
    user: CurrentUser, limit: int = 100, db: AsyncSession = Depends(database_session), q: str = "", cursor: str | None = None, paged: bool = False
) -> list[dict] | dict:
    require_super_admin(user)
    limit = min(500, max(1, limit))
    query = (
        select(UserModel)
        .options(
            load_only(
                UserModel.id,
                UserModel.username,
                UserModel.display_name,
                UserModel.role,
                UserModel.status,
                UserModel.created_at,
                UserModel.must_change_password,
                UserModel.daily_chat_limit,
                UserModel.daily_image_limit,
                UserModel.daily_video_limit,
            )
        )
        .where(UserModel.deleted_at.is_(None))
    )
    if keyword := q.strip():
        query = query.where(or_(UserModel.username.icontains(keyword, autoescape=True), UserModel.display_name.icontains(keyword, autoescape=True)))
    if cursor:
        timestamp, _, last_id = cursor.partition("|")
        try:
            created_at = datetime.fromisoformat(timestamp)
        except ValueError:
            raise HTTPException(422, "用户分页游标无效") from None
        if not last_id:
            raise HTTPException(422, "用户分页游标无效")
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        query = query.where(tuple_(UserModel.created_at, UserModel.id) > (created_at, last_id))
    wants_page = paged or cursor is not None
    items = list(await db.scalars(query.order_by(UserModel.created_at, UserModel.id).limit(limit + int(wants_page))))
    page = items[:limit]
    await attach_admin_access_many(db, page)
    rows = [{**user_public(item), "status": item.status, "createdAt": item.created_at.isoformat()} for item in page]
    if wants_page:
        next_cursor = f"{page[-1].created_at.isoformat()}|{page[-1].id}" if len(items) > limit else None
        return {"items": rows, "nextCursor": next_cursor}
    return rows


@router.post("/admin/users", status_code=201)
async def create_user(payload: UserCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    require_super_admin(user)
    username = payload.username.strip().lower()
    exists = (await db.execute(select(UserModel).where(UserModel.username == username))).scalar_one_or_none()
    if exists:
        raise HTTPException(409, "用户名已存在")
    item = UserModel(
        id=uid("user"),
        username=username,
        password_hash=await password_work(hash_password, payload.password),
        display_name=payload.display_name,
        role=payload.role,
        must_change_password=True,
        daily_chat_limit=payload.daily_chat_limit or settings.daily_chat_limit,
        daily_image_limit=payload.daily_image_limit or settings.daily_image_limit,
        daily_video_limit=payload.daily_video_limit or settings.daily_video_limit,
    )
    db.add(item)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if await db.scalar(select(UserModel.id).where(UserModel.username == username)):
            raise HTTPException(409, "用户名已存在") from None
        raise
    return user_public(item)


@router.patch("/admin/users/{user_id}")
async def update_user(user_id: str, payload: UserUpdate, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    require_super_admin(user)
    item = await db.scalar(select(UserModel).where(UserModel.id == user_id))
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "用户不存在")
    changes = payload.model_dump(exclude_unset=True)
    if any(value is None for value in changes.values()):
        raise HTTPException(422, "用户字段不能为空")
    if user_id == user.id and (changes.get("role", item.role) != item.role or changes.get("status", item.status) != "active"):
        raise HTTPException(422, "不能停用或降低当前管理员自己的权限")
    before = {key: getattr(item, key) for key in changes}
    security_changed = any(key in changes and changes[key] != getattr(item, key) for key in ("role", "status"))
    for key, value in changes.items():
        setattr(item, key, value)
    if security_changed:
        item.auth_version += 1
        await revoke_all_refresh_tokens(user_id, db)
        if item.role == "user":
            await db.execute(update(UserAdminRoleModel).where(UserAdminRoleModel.user_id == user_id, UserAdminRoleModel.deleted_at.is_(None)).values(deleted_at=utcnow()))
    db.add(
        AdminOperationLogModel(
            id=uid("audit"),
            admin_user_id=user.id,
            action="user.update",
            target_type="user",
            target_id=user_id,
            before_data=before,
            after_data=changes,
            client_ip=request.client.host if request.client else None,
        )
    )
    await db.commit()
    return user_public(item)


@router.put("/admin/users/{user_id}/admin-role")
async def update_user_admin_role(
    user_id: str,
    payload: UserAdminRoleUpdate,
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
) -> dict:
    require_super_admin(user)
    item = await db.scalar(select(UserModel).where(UserModel.id == user_id))
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "用户不存在")
    if user_id == user.id and payload.admin_role_code != "super_admin":
        raise HTTPException(422, "不能移除当前超级管理员自己的权限")
    previous_role = item.role
    before_roles = list(
        (
            await db.execute(
                select(AdminRoleModel.code)
                .join(UserAdminRoleModel, UserAdminRoleModel.role_id == AdminRoleModel.id)
                .where(UserAdminRoleModel.user_id == user_id, UserAdminRoleModel.deleted_at.is_(None))
            )
        )
        .scalars()
        .all()
    )
    now = utcnow()
    links = list(
        (
            await db.execute(
                select(UserAdminRoleModel).where(
                    UserAdminRoleModel.user_id == user_id,
                    UserAdminRoleModel.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for link in links:
        link.deleted_at = now
    if payload.admin_role_code == "none":
        item.role = "user"
    else:
        role = (
            await db.execute(
                select(AdminRoleModel).where(
                    AdminRoleModel.code == payload.admin_role_code,
                    AdminRoleModel.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if not role:
            raise HTTPException(500, "后台角色尚未初始化")
        item.role = "admin"
        reusable = next((link for link in links if link.role_id == role.id), None)
        if reusable:
            reusable.deleted_at = None
        else:
            db.add(UserAdminRoleModel(id=uid("uar"), user_id=user_id, role_id=role.id))
    db.add(
        AdminOperationLogModel(
            id=uid("audit"),
            admin_user_id=user.id,
            action="user.admin_role.update",
            target_type="user",
            target_id=user_id,
            before_data={"roles": before_roles},
            after_data={"role": payload.admin_role_code},
            client_ip=request.client.host if request.client else None,
        )
    )
    expected_roles = set() if payload.admin_role_code == "none" else {payload.admin_role_code}
    if previous_role != item.role or set(before_roles) != expected_roles:
        item.auth_version += 1
        await revoke_all_refresh_tokens(user_id, db)
    await db.commit()
    await attach_admin_access(db, item)
    return user_public(item)


@router.delete("/admin/users/{user_id}")
async def delete_user(user_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    require_super_admin(user)
    if user_id == user.id:
        raise HTTPException(422, "不能删除当前登录用户")
    item = await db.scalar(select(UserModel).where(UserModel.id == user_id))
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "用户不存在")
    now = utcnow()
    item.deleted_at = now
    item.status = "disabled"
    projects = list((await db.execute(select(ProjectModel).where(ProjectModel.user_id == user_id, ProjectModel.deleted_at.is_(None)))).scalars().all())
    task_ids = list(
        (
            await db.execute(
                select(ProjectTaskModel.id).where(ProjectTaskModel.project_id.in_([p.id for p in projects]) if projects else False, ProjectTaskModel.deleted_at.is_(None))
            )
        )
        .scalars()
        .all()
    )
    for project in projects:
        project.deleted_at = now
    await soft_delete_task_tree(db, task_ids, now)
    for model in (RefreshTokenModel, DigitalHumanStyleModel, DigitalHumanModel, ChatSessionModel, GenerationJobModel, MaterialExportModel, ProjectAudioAssetModel):
        await db.execute(update(model).where(model.user_id == user_id, model.deleted_at.is_(None)).values(deleted_at=now))
    session_ids = list((await db.execute(select(ChatSessionModel.id).where(ChatSessionModel.user_id == user_id))).scalars().all())
    if session_ids:
        await db.execute(update(ChatMessageModel).where(ChatMessageModel.session_id.in_(session_ids), ChatMessageModel.deleted_at.is_(None)).values(deleted_at=now))
    await db.commit()
    return {"ok": True}
