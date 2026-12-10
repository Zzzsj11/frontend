from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, LifecycleMixin


class UserModel(LifecycleMixin, Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(120), default="")
    role: Mapped[str] = mapped_column(String(32), default="user")
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    auth_version: Mapped[int] = mapped_column(Integer, default=0)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    daily_chat_limit: Mapped[int] = mapped_column(Integer, default=1000)
    daily_image_limit: Mapped[int] = mapped_column(Integer, default=1000)
    daily_video_limit: Mapped[int] = mapped_column(Integer, default=1000)
    generation_preferences: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class RefreshTokenModel(LifecycleMixin, Base):
    __tablename__ = "refresh_tokens"
    family_id: Mapped[str] = mapped_column(String(80), default="", server_default="", index=True)
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(80), nullable=True)


class AdminRoleModel(LifecycleMixin, Base):
    __tablename__ = "admin_roles"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")


class AdminPermissionModel(LifecycleMixin, Base):
    __tablename__ = "admin_permissions"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    code: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))


class AdminRolePermissionModel(LifecycleMixin, Base):
    __tablename__ = "admin_role_permissions"
    __table_args__ = (
        Index(
            "uq_admin_role_permission_active",
            "role_id",
            "permission_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    role_id: Mapped[str] = mapped_column(ForeignKey("admin_roles.id"), index=True)
    permission_id: Mapped[str] = mapped_column(ForeignKey("admin_permissions.id"), index=True)


class UserAdminRoleModel(LifecycleMixin, Base):
    __tablename__ = "user_admin_roles"
    __table_args__ = (
        Index(
            "uq_user_admin_role_active",
            "user_id",
            "role_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    role_id: Mapped[str] = mapped_column(ForeignKey("admin_roles.id"), index=True)
