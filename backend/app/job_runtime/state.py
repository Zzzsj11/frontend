from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import func

from ..models import GenerationJobModel

JobRunner = Callable[["Job"], Awaitable[dict[str, Any]]]


class JobExpiredError(RuntimeError):
    """The durable job is no longer eligible to continue execution."""


def _timestamp(value: datetime | float) -> float:
    if isinstance(value, float):
        return value
    # SQLite 读出的 naive 时间按 UTC 解释（生产 PostgreSQL 读出本就走 aware）
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def unverified_video_failure():
    job = GenerationJobModel
    return (
        (job.kind == "video")
        & (job.provider == "all-in-one")
        & (job.status == "failed")
        & job.provider_task_id.is_not(None)
        & (job.provider_task_id != "")
        & ~func.coalesce(job.request["_verifiedFailureTaskId"].as_string() == job.provider_task_id, False)
        & ~func.coalesce(job.request["_adminRetryOverride"]["platformTaskId"].as_string() == job.provider_task_id, False)
    )


def needs_provider_reconciliation(job) -> bool:
    if job.phase in {"manual_review", "auto_reconciling"}:
        return True
    if job.status != "failed" or not job.provider_task_id:
        return False
    if job.kind == "video" and job.provider == "all-in-one":
        from ..all_in_one import confirmed_generation_failure

        snapshot = job.request or {}
        if (snapshot.get("_adminRetryOverride") or {}).get("platformTaskId") == job.provider_task_id:
            return False
        return snapshot.get("_verifiedFailureTaskId") != job.provider_task_id and not confirmed_generation_failure(
            job.provider_task_id, snapshot.get("_providerTerminalResponse") or {}
        )
    error = job.error or ""
    return "核查原任务" in error or (job.kind == "image" and ("生成超过10分钟" in error or error.startswith("查询生成状态连续失败")))


def automatic_reconciliation(job) -> bool:
    return (
        job.kind == "video"
        and job.status == "failed"
        and (job.provider or (job.request or {}).get("_provider")) == "all-in-one"
        and bool(job.provider_task_id or job.idempotency_key)
        and needs_provider_reconciliation(job)
    )


def video_query_identity():
    """SQL equivalent of the platform and original request identity checks."""
    job = GenerationJobModel
    provider = func.coalesce(func.nullif(job.provider, ""), job.request["_provider"].as_string())
    return (provider == "all-in-one") & (func.coalesce(func.nullif(job.provider_task_id, ""), func.nullif(job.idempotency_key, "")).is_not(None))


def public_phase(job) -> str:
    if (
        job.status == "failed"
        and job.kind == "video"
        and not job.provider_task_id
        and ((job.request or {}).get("_providerSubmissionResponse") or {}).get("videoCreateOutcome") == "failed"
        and not needs_provider_reconciliation(job)
    ):
        return "video_create_failed"
    return "auto_reconciling" if automatic_reconciliation(job) else "manual_review" if needs_provider_reconciliation(job) else job.phase


@dataclass
class Job:
    id: str
    kind: str
    status: str = "queued"
    progress: int = 0
    result: dict[str, Any] | None = None
    error: str | None = None
    created_at: float = 0
    updated_at: float = 0
    user_id: str | None = None
    project_id: str | None = None
    project_task_id: str | None = None
    storyboard_line_id: str | None = None
    request: dict[str, Any] | None = None
    provider: str | None = None
    provider_task_id: str | None = None
    started_at: float | None = None
    provider_submitted_at: float | None = None
    idempotency_key: str | None = None
    worker_id: str | None = None
    phase: str = "queued"
    execution_lease: tuple[str, str] | None = None
    database_pool_reserved: bool = False
    attempt: int = 1
    video_metadata_probed: bool = False

    def public(self) -> dict[str, Any]:
        from .public_response import public_status

        return {**public_status(self), "created_at": self.created_at, "updated_at": self.updated_at, "attempt": self.attempt}

    def cache_snapshot(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": "running" if automatic_reconciliation(self) else self.status,
            "progress": self.progress,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "provider": self.provider,
            "provider_task_id": self.provider_task_id,
            "idempotency_key": self.idempotency_key,
            "phase": public_phase(self),
            "retryAllowed": self.status not in {"queued", "running"} and not needs_provider_reconciliation(self),
            "attempt": self.attempt,
        }


def job_from_row(model: GenerationJobModel) -> Job:
    return Job(
        id=model.id,
        kind=model.kind,
        status=model.status,
        progress=model.progress,
        result=model.result,
        error=model.error,
        created_at=_timestamp(model.created_at),
        updated_at=_timestamp(model.updated_at),
        user_id=model.user_id,
        project_id=model.project_id,
        project_task_id=model.project_task_id,
        storyboard_line_id=model.storyboard_line_id,
        request=model.request,
        provider=model.provider,
        provider_task_id=model.provider_task_id,
        started_at=_timestamp(model.started_at or model.claimed_at) if model.started_at or model.claimed_at else None,
        provider_submitted_at=_timestamp(model.provider_submitted_at) if model.provider_submitted_at else None,
        idempotency_key=model.idempotency_key,
        worker_id=model.worker_id,
        phase=model.phase or "queued",
        attempt=model.attempt,
    )
