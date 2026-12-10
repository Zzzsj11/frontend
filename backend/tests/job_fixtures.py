from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from conftest import TEST_DB


def _insert_job(
    job_id: str,
    *,
    db_path=TEST_DB,
    kind: str = "image",
    status: str = "queued",
    provider_task_id: str | None = None,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
) -> None:
    now = (updated_at or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S.%f")
    created = (created_at or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S.%f")
    connection = sqlite3.connect(db_path, timeout=10)
    try:
        connection.execute(
            "INSERT INTO generation_jobs (id, kind, status, progress, request, attempt, provider, provider_task_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (job_id, kind, status, 10, "{}", 1, "yinghe" if provider_task_id else None, provider_task_id, created, now),
        )
        connection.commit()
    finally:
        connection.close()


def _job_row(job_id: str, *, db_path=TEST_DB) -> dict:
    connection = sqlite3.connect(db_path, timeout=10)
    try:
        connection.row_factory = sqlite3.Row
        return dict(connection.execute("SELECT * FROM generation_jobs WHERE id = ?", (job_id,)).fetchone())
    finally:
        connection.close()


def _insert_owned_job(job_id: str, *, db_path=TEST_DB, user_id: str, kind: str = "image", status: str = "queued", deleted: bool = False) -> None:
    """带属主的任务插入：_check_concurrency 按 user_id + kind + 活跃状态计数。"""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    connection = sqlite3.connect(db_path, timeout=10)
    try:
        connection.execute(
            "INSERT INTO generation_jobs (id, kind, status, progress, request, attempt, user_id, created_at, updated_at, deleted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (job_id, kind, status, 10, "{}", 1, user_id, now, now, now if deleted else None),
        )
        connection.commit()
    finally:
        connection.close()
