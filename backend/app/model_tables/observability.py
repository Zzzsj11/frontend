from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, LifecycleMixin


class LlmCallLogModel(LifecycleMixin, Base):
    """分镜 LLM 调用全量留痕：请求消息、返回原文、耗时与 token 用量。"""

    __tablename__ = "llm_call_logs"
    generation_origin: Mapped[str] = mapped_column(String(32), default="business", server_default="business", index=True)
    agent_name: Mapped[str] = mapped_column(String(80), default="", server_default="", index=True)
    agent_run_id: Mapped[str] = mapped_column(String(160), default="", server_default="", index=True)
    test_run_id: Mapped[str] = mapped_column(String(160), default="", server_default="")
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    project_task_id: Mapped[str | None] = mapped_column(ForeignKey("project_tasks.id"), nullable=True, index=True)
    storyboard_line_id: Mapped[str | None] = mapped_column(ForeignKey("storyboard_lines.id"), nullable=True, index=True)
    generation_job_id: Mapped[str | None] = mapped_column(ForeignKey("generation_jobs.id"), nullable=True, index=True)
    operation: Mapped[str] = mapped_column(String(80), index=True)
    provider: Mapped[str] = mapped_column(String(80), default="")
    model: Mapped[str] = mapped_column(String(160), default="")
    request_id: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="ok", index=True)
    error: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cached_input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    request_messages: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    response_text: Mapped[str] = mapped_column(Text, default="")
    # 本次调用命中的提示词模板版本（空串/0 表示内置兜底或未接入注册中心）
    prompt_key: Mapped[str] = mapped_column(String(120), default="", index=True)
    prompt_version: Mapped[int] = mapped_column(Integer, default=0)


class ApiErrorLogModel(LifecycleMixin, Base):
    __tablename__ = "api_error_logs"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    error_code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    method: Mapped[str] = mapped_column(String(16))
    path: Mapped[str] = mapped_column(Text)
    query_string: Mapped[str] = mapped_column(Text, default="")
    status_code: Mapped[int] = mapped_column(Integer, index=True)
    error_type: Mapped[str] = mapped_column(String(160), index=True)
    message: Mapped[str] = mapped_column(Text)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    traceback: Mapped[str] = mapped_column(Text, default="")
    client_ip: Mapped[str | None] = mapped_column(String(80), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)


class ApiRequestLogModel(LifecycleMixin, Base):
    """测试流量的 API 请求耗时留痕；仅带 X-Test-Run-Id 头或开启全量开关的请求才会入库。"""

    __tablename__ = "api_request_logs"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(120), default="", index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    method: Mapped[str] = mapped_column(String(16))
    path: Mapped[str] = mapped_column(Text)
    route_template: Mapped[str | None] = mapped_column(Text)
    query_string: Mapped[str] = mapped_column(Text, default="")
    status_code: Mapped[int] = mapped_column(Integer, index=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    client_ip: Mapped[str | None] = mapped_column(String(80), nullable=True)


class AdminOperationLogModel(LifecycleMixin, Base):
    __tablename__ = "admin_operation_logs"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    admin_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(String(120), index=True)
    target_type: Mapped[str] = mapped_column(String(80), index=True)
    target_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    before_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    after_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    client_ip: Mapped[str | None] = mapped_column(String(80), nullable=True)


class ServerMetricSampleModel(LifecycleMixin, Base):
    __tablename__ = "server_metric_samples"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    source: Mapped[str] = mapped_column(String(120), default="primary", index=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    boot_id: Mapped[str] = mapped_column(String(80), default="")
    interface: Mapped[str] = mapped_column(String(80), default="")
    cpu_percent: Mapped[float] = mapped_column(Float, default=0)
    cpu_iowait_percent: Mapped[float] = mapped_column(Float, default=0)
    load_1: Mapped[float] = mapped_column(Float, default=0)
    load_5: Mapped[float] = mapped_column(Float, default=0)
    load_15: Mapped[float] = mapped_column(Float, default=0)
    memory_total_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    memory_available_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    swap_total_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    swap_free_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    disk_total_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    disk_available_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    network_tx_bytes_total: Mapped[int] = mapped_column(BigInteger, default=0)
    network_rx_bytes_total: Mapped[int] = mapped_column(BigInteger, default=0)
    network_tx_bps: Mapped[float] = mapped_column(Float, default=0)
    network_rx_bps: Mapped[float] = mapped_column(Float, default=0)
    disk_read_bps: Mapped[float] = mapped_column(Float, default=0)
    disk_write_bps: Mapped[float] = mapped_column(Float, default=0)
    disk_read_iops: Mapped[float] = mapped_column(Float, default=0)
    disk_write_iops: Mapped[float] = mapped_column(Float, default=0)
    filesystems: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    containers: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    workloads: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class ServerTrafficMonthModel(LifecycleMixin, Base):
    __tablename__ = "server_traffic_months"
    __table_args__ = (UniqueConstraint("source", "month", name="uq_server_traffic_source_month"),)
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    source: Mapped[str] = mapped_column(String(120), default="primary", index=True)
    month: Mapped[date] = mapped_column(Date, index=True)
    quota_bytes: Mapped[int] = mapped_column(BigInteger)
    egress_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    last_counter_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    last_boot_id: Mapped[str] = mapped_column(String(80), default="")


class ServerAlertEventModel(LifecycleMixin, Base):
    __tablename__ = "server_alert_events"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    source: Mapped[str] = mapped_column(String(120), default="primary", index=True)
    alert_key: Mapped[str] = mapped_column(String(120), index=True)
    severity: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    title: Mapped[str] = mapped_column(String(255))
    message: Mapped[str] = mapped_column(Text, default="")
    current_value: Mapped[float] = mapped_column(Float, default=0)
    threshold_value: Mapped[float] = mapped_column(Float, default=0)
    first_triggered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class ServerMaintenanceRunModel(LifecycleMixin, Base):
    __tablename__ = "server_maintenance_runs"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    requested_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(120), default="primary", index=True)
    action: Mapped[str] = mapped_column(String(80), index=True)
    trigger: Mapped[str] = mapped_column(String(32), default="manual", index=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(32), default="completed", index=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
