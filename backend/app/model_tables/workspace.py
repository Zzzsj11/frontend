from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, LifecycleMixin


class ProjectModel(LifecycleMixin, Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    artist: Mapped[str | None] = mapped_column(String(255), nullable=True)
    song_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    cover_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, index=True)


class ProjectTaskModel(LifecycleMixin, Base):
    __tablename__ = "project_tasks"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    title: Mapped[str] = mapped_column(String(255))
    storyboard_type: Mapped[str] = mapped_column(String(32), default="manual", index=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    source_ass_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra_requirement: Mapped[str] = mapped_column(Text, default="")
    overall_prompt: Mapped[str] = mapped_column(Text, default="")
    storyboard_config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class ProjectAudioAssetModel(LifecycleMixin, Base):
    """项目级歌曲音轨；用于试听和用户主动发起的 MV 成片导出。"""

    __tablename__ = "project_audio_assets"
    __table_args__ = (
        Index(
            "uq_project_audio_current_active",
            "project_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND is_current = true"),
            sqlite_where=text("deleted_at IS NULL AND is_current = 1"),
        ),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    original_filename: Mapped[str] = mapped_column(String(512))
    audio_url: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str] = mapped_column(String(120), default="audio/mpeg")
    file_size: Mapped[int] = mapped_column(BigInteger)
    duration_seconds: Mapped[float] = mapped_column(Float)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class DigitalHumanStyleModel(LifecycleMixin, Base):
    __tablename__ = "digital_human_styles"
    __table_args__ = (Index("uq_dh_style_user_name_active", "user_id", "name", unique=True, postgresql_where=text("deleted_at IS NULL"), sqlite_where=text("deleted_at IS NULL")),)
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    scope: Mapped[str] = mapped_column(String(32), default="private", index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class DigitalHumanModel(LifecycleMixin, Base):
    __tablename__ = "digital_humans"
    __table_args__ = (Index("uq_digital_human_asset_code_active", "asset_code", unique=True, postgresql_where=text("deleted_at IS NULL"), sqlite_where=text("deleted_at IS NULL")),)
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    style_id: Mapped[str | None] = mapped_column(ForeignKey("digital_human_styles.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    avatar_url: Mapped[str] = mapped_column(Text)
    avatar_file_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    avatar_thumbnail_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # AIGC 平台虚拟资产链接（asset://xxx）：生成视频时用其替代原始 TOS 路径，以通过真人人脸校验
    asset_avatar_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    avatar_prompt: Mapped[str] = mapped_column(Text, default="")
    asset_code: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    gender: Mapped[str | None] = mapped_column(String(32), nullable=True)
    age_description: Mapped[str] = mapped_column(String(255), default="")
    appearance_style: Mapped[str] = mapped_column(Text, default="")
    clothing_description: Mapped[str] = mapped_column(Text, default="")
    suitable_music_styles: Mapped[str] = mapped_column(Text, default="")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(32), default="uploaded")
    scope: Mapped[str] = mapped_column(String(32), default="private", index=True)
    status: Mapped[str] = mapped_column(String(32), default="active")


class ProjectCastModel(LifecycleMixin, Base):
    __tablename__ = "project_cast"
    __table_args__ = (
        Index(
            "uq_task_cast_human_active", "project_task_id", "digital_human_id", unique=True, postgresql_where=text("deleted_at IS NULL"), sqlite_where=text("deleted_at IS NULL")
        ),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    project_task_id: Mapped[str] = mapped_column(ForeignKey("project_tasks.id"), index=True)
    digital_human_id: Mapped[str] = mapped_column(ForeignKey("digital_humans.id"), index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class StoryboardLineModel(LifecycleMixin, Base):
    __tablename__ = "storyboard_lines"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    project_task_id: Mapped[str] = mapped_column(ForeignKey("project_tasks.id"), index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(32), default="manual")
    shot_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    planned_duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    lyrics: Mapped[str] = mapped_column(Text, default="")
    lyrics_zh: Mapped[str | None] = mapped_column(Text, nullable=True)
    start_time: Mapped[float | None] = mapped_column(Float, nullable=True)
    end_time: Mapped[float | None] = mapped_column(Float, nullable=True)
    scene_prompt: Mapped[str] = mapped_column(Text, default="")
    shot_prompt: Mapped[str] = mapped_column(Text, default="")
    original_prompt: Mapped[str] = mapped_column(Text, default="")
    optimized_prompt: Mapped[str] = mapped_column(Text, default="")
    reference_media: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    optimizer_provider: Mapped[str] = mapped_column(String(32), default="")
    optimization_task_id: Mapped[str | None] = mapped_column(ForeignKey("prompt_optimization_tasks.id", ondelete="SET NULL"), nullable=True, index=True)
    shot_options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    generation_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    generation_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation_attempt: Mapped[int] = mapped_column(Integer, default=0)
    prompt_context_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StoryboardLineCastModel(LifecycleMixin, Base):
    __tablename__ = "storyboard_line_cast"
    __table_args__ = (
        Index(
            "uq_line_cast_human_active", "storyboard_line_id", "digital_human_id", unique=True, postgresql_where=text("deleted_at IS NULL"), sqlite_where=text("deleted_at IS NULL")
        ),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    storyboard_line_id: Mapped[str] = mapped_column(ForeignKey("storyboard_lines.id"), index=True)
    digital_human_id: Mapped[str] = mapped_column(ForeignKey("digital_humans.id"), index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
