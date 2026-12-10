from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import AdminPermissionModel, AdminRoleModel, AdminRolePermissionModel, UserAdminRoleModel, UserModel

SUPER_ADMIN_ROLE = "super_admin"
ASS_ADMIN_ROLE = "ass_admin"
SONG_EMOTIONS_READ = "song_emotions.read"
SONG_EMOTIONS_MANAGE = "song_emotions.manage"
STORYBOARD_OPTIONS_READ = "storyboard_options.read"
STORYBOARD_OPTIONS_MANAGE = "storyboard_options.manage"


async def _admin_access_by_user(db: AsyncSession, admin_ids: list[str]) -> dict[str, tuple[list[str], list[str]]]:
    if not admin_ids:
        return {}
    rows = await db.execute(
        select(UserAdminRoleModel.user_id, AdminRoleModel.code, AdminPermissionModel.code)
        .select_from(UserAdminRoleModel)
        .join(AdminRoleModel, AdminRoleModel.id == UserAdminRoleModel.role_id)
        .outerjoin(AdminRolePermissionModel, and_(AdminRolePermissionModel.role_id == AdminRoleModel.id, AdminRolePermissionModel.deleted_at.is_(None)))
        .outerjoin(AdminPermissionModel, and_(AdminPermissionModel.id == AdminRolePermissionModel.permission_id, AdminPermissionModel.deleted_at.is_(None)))
        .where(UserAdminRoleModel.user_id.in_(admin_ids), UserAdminRoleModel.deleted_at.is_(None), AdminRoleModel.deleted_at.is_(None))
    )
    grouped: dict[str, tuple[set[str], set[str]]] = {}
    for owner, role, permission in rows:
        roles, permissions = grouped.setdefault(owner, (set(), set()))
        roles.add(role)
        if permission:
            permissions.add(permission)
    return {owner: (sorted(roles), sorted(permissions)) for owner, (roles, permissions) in grouped.items()}


async def load_admin_access(db: AsyncSession, user: UserModel) -> tuple[list[str], list[str]]:
    if user.role != "admin":
        return [], []
    return (await _admin_access_by_user(db, [user.id])).get(user.id, ([], []))


async def attach_admin_access_many(db: AsyncSession, users: list[UserModel]) -> None:
    access = await _admin_access_by_user(db, [user.id for user in users if user.role == "admin"])
    for user in users:
        user.admin_role_codes, user.admin_permissions = access.get(user.id, ([], []))


async def attach_admin_access(db: AsyncSession, user: UserModel) -> None:
    roles, permissions = await load_admin_access(db, user)
    user.admin_role_codes = roles
    user.admin_permissions = permissions


def is_super_admin(user: UserModel) -> bool:
    return user.role == "admin" and SUPER_ADMIN_ROLE in getattr(user, "admin_role_codes", [])


def require_super_admin(user: UserModel) -> None:
    if not is_super_admin(user):
        raise HTTPException(403, "需要超级管理员权限")


def require_permission(user: UserModel, permission: str) -> None:
    if is_super_admin(user):
        return
    if user.role != "admin" or permission not in getattr(user, "admin_permissions", []):
        raise HTTPException(403, "无此后台功能权限")
