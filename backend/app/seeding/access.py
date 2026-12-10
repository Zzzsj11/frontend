from __future__ import annotations

from sqlalchemy import select

from app.models import AdminPermissionModel, AdminRoleModel, AdminRolePermissionModel


async def seed_access(session) -> None:
    role = await session.get(AdminRoleModel, "admin-role-super")
    if not role:
        role = AdminRoleModel(id="admin-role-super", code="super_admin", name="超级管理员", description="拥有全部后台权限")
        session.add(role)
    ass_role = await session.get(AdminRoleModel, "admin-role-ass")
    if not ass_role:
        ass_role = AdminRoleModel(id="admin-role-ass", code="ass_admin", name="内容配置管理员", description="管理歌曲情感库与通用分类")
        session.add(ass_role)
    else:
        ass_role.name = "内容配置管理员"
        ass_role.description = "管理歌曲情感库与通用分类"
    permissions = [
        ("dashboard.read", "查看仪表盘"),
        ("users.manage", "管理用户"),
        ("models.manage", "管理模型"),
        ("assets.manage", "管理系统资产"),
        ("logs.read", "查看日志"),
        ("song_emotions.read", "查看 ASS 歌曲情感库"),
        ("song_emotions.manage", "管理 ASS 歌曲情感库"),
        ("storyboard_options.read", "查看通用分类"),
        ("storyboard_options.manage", "管理通用分类"),
    ]
    for code, name in permissions:
        pid = f"admin-perm-{code.replace('.', '-')}"
        permission = await session.get(AdminPermissionModel, pid)
        if not permission:
            permission = AdminPermissionModel(id=pid, code=code, name=name)
            session.add(permission)
        super_link = (
            await session.execute(
                select(AdminRolePermissionModel).where(
                    AdminRolePermissionModel.role_id == role.id,
                    AdminRolePermissionModel.permission_id == pid,
                )
            )
        ).scalar_one_or_none()
        if not super_link:
            session.add(AdminRolePermissionModel(id=f"arp-super-{code.replace('.', '-')}", role_id=role.id, permission_id=pid))
        if code.startswith(("song_emotions.", "storyboard_options.")):
            ass_link = (
                await session.execute(
                    select(AdminRolePermissionModel).where(
                        AdminRolePermissionModel.role_id == ass_role.id,
                        AdminRolePermissionModel.permission_id == pid,
                    )
                )
            ).scalar_one_or_none()
            if not ass_link:
                session.add(AdminRolePermissionModel(id=f"arp-ass-{code.replace('.', '-')}", role_id=ass_role.id, permission_id=pid))
