from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from job_fixtures import _insert_job, _job_row


async def test_recover_stale_jobs_resumes_recent_and_fails_orphans(isolated_jobs_db) -> None:
    from app.jobs import jobs as job_manager

    _insert_job("job-orphan", db_path=isolated_jobs_db, status="running")
    _insert_job("job-interrupted-submit", db_path=isolated_jobs_db, kind="video", status="running")
    with sqlite3.connect(isolated_jobs_db) as connection:
        connection.execute("UPDATE generation_jobs SET phase = 'submitting_provider' WHERE id = 'job-interrupted-submit'")

    _insert_job("job-expired", db_path=isolated_jobs_db, status="running", provider_task_id="pt-old", created_at=datetime.now(timezone.utc) - timedelta(hours=3))
    _insert_job("job-resumable", db_path=isolated_jobs_db, status="running", provider_task_id="pt-new")

    resumed: list[str] = []

    async def fake_runner(job) -> dict:
        resumed.append(job.id)
        return {"ok": True}

    result = await job_manager.recover_stale_jobs(fake_runner)
    assert result == {"resumed": 1, "failed": 3}
    assert "核查原任务" in _job_row("job-interrupted-submit", db_path=isolated_jobs_db)["error"]
    for _ in range(100):
        if _job_row("job-resumable", db_path=isolated_jobs_db)["status"] == "succeeded":
            break
        await asyncio.sleep(0.05)
    assert resumed == ["job-resumable"]
    assert _job_row("job-resumable", db_path=isolated_jobs_db)["status"] == "succeeded"
    assert "中断" in _job_row("job-orphan", db_path=isolated_jobs_db)["error"]
    assert "过期" in _job_row("job-expired", db_path=isolated_jobs_db)["error"]


async def test_worker_requeues_replayable_storyboard_job_with_bounded_attempts(isolated_jobs_db) -> None:
    from app.worker_recovery import _recover_stale

    stale = datetime.now(timezone.utc) - timedelta(minutes=10)
    await asyncio.to_thread(_insert_job, "job-ass-replay", db_path=isolated_jobs_db, kind="ass_outline", status="running", updated_at=stale)

    resumed, failed = await _recover_stale(("ass_outline",), ())

    assert (resumed, failed) == (1, 0)
    row = _job_row("job-ass-replay", db_path=isolated_jobs_db)
    assert row["status"] == "queued"
    assert row["attempt"] == 2

    connection = sqlite3.connect(isolated_jobs_db, timeout=10)
    try:
        connection.execute("UPDATE generation_jobs SET status = 'running', attempt = 3, updated_at = ? WHERE id = ?", (stale.strftime("%Y-%m-%d %H:%M:%S.%f"), "job-ass-replay"))
        connection.commit()
    finally:
        connection.close()

    resumed, failed = await _recover_stale(("ass_outline",), ())
    assert (resumed, failed) == (0, 1)
    row = _job_row("job-ass-replay", db_path=isolated_jobs_db)
    assert row["status"] == "failed"
    assert "重试次数" in row["error"]


async def test_worker_claim_records_owner_and_lease(isolated_jobs_db) -> None:
    from app.worker_claims import _claim

    _insert_job("job-lease-claim", db_path=isolated_jobs_db, kind="chat")
    claimed = await _claim(("chat",), (), "worker-test-owner")
    assert claimed is not None and claimed.id == "job-lease-claim"
    row = _job_row("job-lease-claim", db_path=isolated_jobs_db)
    assert row["worker_id"] == "worker-test-owner"
    assert row["phase"] == "claimed"
    assert row["claimed_at"] and row["heartbeat_at"] and row["lease_expires_at"]


def test_worker_claim_priority_balances_active_jobs_across_project_tasks() -> None:
    from types import SimpleNamespace

    from app.worker_claims import _claim_priority

    now = datetime.now(timezone.utc)
    busy = SimpleNamespace(project_task_id="task-busy", created_at=now - timedelta(minutes=1))
    idle = SimpleNamespace(project_task_id="task-idle", created_at=now)

    selected = min([busy, idle], key=lambda row: _claim_priority(row, {"task-busy": 4}))

    assert selected is idle


async def test_worker_recovers_idempotent_submit_but_not_legacy_uncertain_submit(isolated_jobs_db) -> None:
    from app.worker_recovery import _recover_stale

    stale = datetime.now(timezone.utc) - timedelta(minutes=10)
    future = datetime.now(timezone.utc) + timedelta(minutes=2)
    _insert_job("job-live-lease", db_path=isolated_jobs_db, kind="video", status="running", updated_at=stale)
    _insert_job("job-uncertain-submit", db_path=isolated_jobs_db, kind="video", status="running", updated_at=stale)
    _insert_job("job-idempotent-image", db_path=isolated_jobs_db, kind="image", status="running", updated_at=stale)
    connection = sqlite3.connect(isolated_jobs_db, timeout=10)
    try:
        connection.execute(
            "UPDATE generation_jobs SET lease_expires_at = ?, worker_id = ? WHERE id = ?",
            (future.strftime("%Y-%m-%d %H:%M:%S.%f"), "worker-live", "job-live-lease"),
        )
        connection.execute(
            "UPDATE generation_jobs SET phase = 'submitting_provider', lease_expires_at = ? WHERE id = ?",
            (stale.strftime("%Y-%m-%d %H:%M:%S.%f"), "job-uncertain-submit"),
        )
        connection.execute(
            "UPDATE generation_jobs SET phase = 'submitting_provider', idempotency_key = ?, lease_expires_at = ? WHERE id = ?",
            ("job-idempotent-image:image", stale.strftime("%Y-%m-%d %H:%M:%S.%f"), "job-idempotent-image"),
        )
        connection.execute("UPDATE generation_jobs SET request = ? WHERE id = ?", ('{"_provider":"all-in-one"}', "job-idempotent-image"))
        connection.commit()
    finally:
        connection.close()

    resumed, failed = await _recover_stale(("image", "video"), ())
    assert (resumed, failed) == (1, 1)
    assert _job_row("job-live-lease", db_path=isolated_jobs_db)["status"] == "running"
    uncertain = _job_row("job-uncertain-submit", db_path=isolated_jobs_db)
    assert uncertain["status"] == "failed"
    assert uncertain["phase"] == "manual_review"
    assert "不支持幂等创建" in uncertain["error"]
    replayable = _job_row("job-idempotent-image", db_path=isolated_jobs_db)
    assert replayable["status"] == "queued"
    assert replayable["phase"] == "queued"
    assert replayable["attempt"] == 2


async def test_recover_stale_storyboard_jobs_marked_failed(client, isolated_jobs_db) -> None:
    from app.storyboards.recovery import recover_stale_storyboard_generation

    stale_time = datetime.now(timezone.utc) - timedelta(minutes=15)
    _insert_job("job-sb-stale", db_path=isolated_jobs_db, kind="storyboard_line", status="running", created_at=stale_time, updated_at=stale_time)
    _insert_job("job-sb-fresh", db_path=isolated_jobs_db, kind="storyboard_line", status="running")

    project = client.post("/api/projects", json={"name": "stale-outline-project"}).json()
    task = client.post(
        f"/api/projects/{project['id']}/tasks",
        json={"title": "stale outline", "storyboard_type": "general"},
    ).json()
    connection = sqlite3.connect(isolated_jobs_db, timeout=10)
    try:
        connection.execute(
            "UPDATE project_tasks SET status = 'outlining', storyboard_config = ?, updated_at = ? WHERE id = ?",
            ('{"outlineProgress":{"phase":"generating","shotsDone":0,"shotsTotal":21}}', stale_time.strftime("%Y-%m-%d %H:%M:%S.%f"), task["id"]),
        )
        connection.commit()
    finally:
        connection.close()

    await recover_stale_storyboard_generation()

    stale_row = _job_row("job-sb-stale", db_path=isolated_jobs_db)
    assert stale_row["status"] == "failed"
    assert "中断" in stale_row["error"]
    assert _job_row("job-sb-fresh", db_path=isolated_jobs_db)["status"] == "running"
    connection = sqlite3.connect(isolated_jobs_db, timeout=10)
    try:
        connection.row_factory = sqlite3.Row
        outline = dict(connection.execute("SELECT status, storyboard_config FROM project_tasks WHERE id = ?", (task["id"],)).fetchone())
    finally:
        connection.close()
    assert outline["status"] == "outline_failed"
    assert "大纲生成进程已中断" in json.loads(outline["storyboard_config"])["outlineProgress"]["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["queued", "running"])
@pytest.mark.parametrize("task_id", [None, "original-task"])
async def test_worker_quarantines_unsupported_media_without_replay(isolated_jobs_db, status, task_id):
    from app.database import session_factory
    from app.models import GenerationJobModel
    from app.worker_claims import _claim
    from app.worker_recovery import _recover_stale

    job_id = f"retired-worker-{status}-{task_id}"
    _insert_job(job_id, db_path=isolated_jobs_db, kind="video", status=status, provider_task_id=task_id, updated_at=datetime.now(timezone.utc) - timedelta(minutes=10))
    async with session_factory() as db:
        job = await db.get(GenerationJobModel, job_id)
        job.request = {"_provider": "retired-provider", "_providerModelId": "MiniMax-H3"}
        job.provider = "retired-provider"
        job.result = {"usage": {"output_seconds": 4}, "sourceUrl": "https://media.test/original.mp4"}
        job.phase = "submitting_provider"
        job.idempotency_key = f"{job_id}:text"
        job.worker_id = "old-worker"
        job.lease_expires_at = datetime.now(timezone.utc) - timedelta(minutes=10)
        await db.commit()
    if status == "queued":
        assert await _claim(("video",), ("retired-provider",)) is None
    else:
        await _recover_stale(("video",), ("retired-provider",))
    async with session_factory() as db:
        job = await db.get(GenerationJobModel, job_id)
        assert (job.status, job.phase) == ("failed", "manual_review")
        assert "不受支持" in job.error
        assert job.provider == "retired-provider"
        assert job.provider_task_id == task_id
        assert job.idempotency_key == f"{job_id}:text"
        assert job.result["usage"] == {"output_seconds": 4}
        assert job.worker_id is None and job.lease_expires_at is None


async def test_workers_keep_pool_jobs_queued_during_redis_outage(isolated_jobs_db, monkeypatch):
    from unittest.mock import AsyncMock

    from app import redis_store
    from app.jobs import JobManager
    from app.worker_claims import _claim

    kind = "regression-pool"
    ids = ["outage-worker-one", "outage-worker-two"]
    for job_id in ids:
        _insert_job(job_id, db_path=isolated_jobs_db, kind=kind)
    with sqlite3.connect(isolated_jobs_db) as db:
        db.executemany("UPDATE generation_jobs SET request = ? WHERE id = ?", [('{"_executionPool":"regression-pool","_executionConcurrency":1}', job_id) for job_id in ids])
    with monkeypatch.context() as patch:
        patch.setattr(redis_store.redis, "eval", AsyncMock(side_effect=ConnectionError()))
        for worker_id in ("worker-a", "worker-b"):
            assert await _claim((kind,), (), worker_id) is None
        assert all(_job_row(job_id, db_path=isolated_jobs_db)["status"] == "queued" for job_id in ids)

    manager = JobManager()
    first = await _claim((kind,), (), "worker-a")
    assert first and first.execution_lease
    runner = AsyncMock(return_value={})
    assert await _claim((kind,), (), "worker-b") is None
    await manager.run_claimed(first, runner)
    second = await _claim((kind,), (), "worker-b")
    assert second and second.id != first.id
    await manager.run_claimed(second, runner)
    assert runner.await_count == 2
    assert all(_job_row(job_id, db_path=isolated_jobs_db)["status"] == "succeeded" for job_id in ids)


async def test_inline_recovery_redispatches_the_same_snapshot(isolated_jobs_db, monkeypatch):
    from unittest.mock import AsyncMock

    from app.jobs import jobs
    from app.storyboards.execution import run_storyboard_job
    from app.storyboards.recovery import recover_stale_storyboard_generation

    job_id = "replayable-snapshot"
    stale_time = datetime.now(timezone.utc) - timedelta(minutes=15)
    _insert_job(job_id, db_path=isolated_jobs_db, kind="storyboard_line", status="running", created_at=stale_time, updated_at=stale_time)
    with sqlite3.connect(isolated_jobs_db) as db:
        db.execute("UPDATE generation_jobs SET request=? WHERE id=?", (json.dumps({"full_context": {}, "allowed_humans": []}), job_id))
    dispatch = AsyncMock()
    monkeypatch.setattr(jobs, "dispatch", dispatch)
    await recover_stale_storyboard_generation()
    dispatch.assert_awaited_once()
    job, runner = dispatch.await_args.args
    assert job.id == job_id and job.attempt == 2
    assert runner is run_storyboard_job
