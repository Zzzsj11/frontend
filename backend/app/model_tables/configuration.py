from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, LifecycleMixin, utcnow


class SongEmotionProfileModel(LifecycleMixin, Base):
    __tablename__ = "song_emotion_profiles"
    song_code: Mapped[str] = mapped_column(String(80), primary_key=True)
    song_name: Mapped[str] = mapped_column(String(255), default="")
    artists: Mapped[str] = mapped_column(Text, default="")
    lyrics: Mapped[str] = mapped_column(Text, default="")
    primary_category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    secondary_category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tertiary_category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    material_category: Mapped[str] = mapped_column(Text, default="")
    seasons: Mapped[str] = mapped_column(String(120), default="")
    atmosphere: Mapped[str] = mapped_column(Text, default="")
    character_setting: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[int] = mapped_column(Integer, default=2, index=True)
    source_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class AiProviderModel(LifecycleMixin, Base):
    __tablename__ = "ai_providers"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    base_url: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)


class H3TestPresetModel(LifecycleMixin, Base):
    """管理员个人的 H3 测试输入与已归档输出。"""

    __tablename__ = "h3_test_presets"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    mode: Mapped[str] = mapped_column(String(32), index=True)
    prompt: Mapped[str] = mapped_column(Text, default="")
    duration: Mapped[float] = mapped_column(Float, default=8)
    aspect_ratio: Mapped[str] = mapped_column(String(80), default="16:9 (Widescreen)")
    input_media: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    output_media: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    task_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    task_status: Mapped[str] = mapped_column(String(32), default="READY", index=True)
    usage_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, index=True)


class AiModelModel(LifecycleMixin, Base):
    __tablename__ = "ai_models"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    provider_id: Mapped[str] = mapped_column(ForeignKey("ai_providers.id"), index=True)
    code: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    modality: Mapped[str] = mapped_column(String(32), index=True)
    provider_model_id: Mapped[str] = mapped_column(String(200))
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    user_visible: Mapped[bool] = mapped_column(Boolean, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class ModelPriceVersionModel(LifecycleMixin, Base):
    __tablename__ = "model_price_versions"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    model_id: Mapped[str] = mapped_column(ForeignKey("ai_models.id"), index=True)
    currency: Mapped[str] = mapped_column(String(16), default="CNY")
    unit: Mapped[str] = mapped_column(String(32), default="request")
    input_price: Mapped[float] = mapped_column(Float, default=0)
    output_price: Mapped[float] = mapped_column(Float, default=0)
    unit_price: Mapped[float] = mapped_column(Float, default=0)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PromptTemplateModel(LifecycleMixin, Base):
    """提示词模板：key 全局唯一；运行时只读 current_version_id 指向的已发布版本。"""

    __tablename__ = "prompt_templates"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    key: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    engine: Mapped[str] = mapped_column(String(32), default="llm", index=True)
    format: Mapped[str] = mapped_column(String(16), default="text")
    variables: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    required_fragments: Mapped[list[str]] = mapped_column(JSON, default=list)
    current_version_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)


class PromptVersionModel(LifecycleMixin, Base):
    """提示词版本：published 后内容不可变；回滚 = 以旧版本内容新建版本再发布。"""

    __tablename__ = "prompt_versions"
    __table_args__ = (UniqueConstraint("template_id", "version", name="uq_prompt_versions_template_version"),)
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    template_id: Mapped[str] = mapped_column(ForeignKey("prompt_templates.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    change_note: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StoryboardOptionItemModel(LifecycleMixin, Base):
    """通用分镜选项：genre 为三级分类树（parent_id 自引用），season/age_group/visual_style 为平铺列表。

    管理后台维护；删除为软删除，已生成项目 storyboard_config 存中文名不受影响。
    """

    __tablename__ = "storyboard_option_items"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("storyboard_option_items.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, index=True)
    cast_policy: Mapped[str | None] = mapped_column(String(32), nullable=True)
