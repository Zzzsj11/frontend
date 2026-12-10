from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, LifecycleMixin


class SceneAssetModel(LifecycleMixin, Base):
    __tablename__ = "scene_assets"
    __table_args__ = (
        Index(
            "uq_scene_current_active",
            "storyboard_line_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND is_current"),
            sqlite_where=text("deleted_at IS NULL AND is_current"),
        ),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    storyboard_line_id: Mapped[str] = mapped_column(ForeignKey("storyboard_lines.id"), index=True)
    generation_job_id: Mapped[str | None] = mapped_column(ForeignKey("generation_jobs.id"), nullable=True, index=True)
    image_url: Mapped[str] = mapped_column(Text)
    image_thumbnail_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="ready")
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class ShotAssetModel(LifecycleMixin, Base):
    __tablename__ = "shot_assets"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    storyboard_line_id: Mapped[str] = mapped_column(ForeignKey("storyboard_lines.id"), index=True)
    generation_job_id: Mapped[str | None] = mapped_column(ForeignKey("generation_jobs.id"), nullable=True, index=True)
    model_code: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    cover_url: Mapped[str] = mapped_column(Text)
    cover_thumbnail_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    video_url: Mapped[str] = mapped_column(Text)
    duration: Mapped[float] = mapped_column(Float)
    resolution: Mapped[str] = mapped_column(String(32), default="1080p")
    requested_resolution: Mapped[str] = mapped_column(String(32), default="1080p")
    provider_resolution: Mapped[str] = mapped_column(String(32), default="")
    actual_width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actual_height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fps: Mapped[float | None] = mapped_column(Float, nullable=True)
    codec: Mapped[str] = mapped_column(String(32), default="")
    actual_duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    file_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    ratio: Mapped[str] = mapped_column(String(32), default="16:9")
    prompt: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="ready")
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class VoiceAssetModel(LifecycleMixin, Base):
    __tablename__ = "voice_assets"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    storyboard_line_id: Mapped[str] = mapped_column(ForeignKey("storyboard_lines.id"), index=True)
    generation_job_id: Mapped[str | None] = mapped_column(ForeignKey("generation_jobs.id"), nullable=True, index=True)
    audio_url: Mapped[str] = mapped_column(Text)
    duration: Mapped[float] = mapped_column(Float)
    voice_config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="ready")
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class MaterialExportModel(LifecycleMixin, Base):
    __tablename__ = "material_exports"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    project_task_id: Mapped[str] = mapped_column(ForeignKey("project_tasks.id"), index=True)
    generation_job_id: Mapped[str | None] = mapped_column(ForeignKey("generation_jobs.id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    stage: Mapped[str] = mapped_column(String(120), default="等待导出")
    export_kind: Mapped[str] = mapped_column(String(24), default="materials", server_default="materials")
    input_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, server_default="{}")
    result_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, server_default="{}")
    total_assets: Mapped[int] = mapped_column(Integer, default=0)
    processed_assets: Mapped[int] = mapped_column(Integer, default=0)
    total_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    processed_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    archive_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    archive_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
