from __future__ import annotations

import asyncio

import pytest
from job_fixtures import _insert_job, _job_row


def test_admin_jobs_collects_tasks_with_filters_and_pagination(client) -> None:
    _insert_job("job-admin-img", kind="image", status="failed", provider_task_id="pt-img-1")
    _insert_job("job-admin-vid", kind="video", status="succeeded", provider_task_id="pt-vid-1")

    listed = client.get("/api/admin/jobs")
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] >= 2
    item = next(row for row in body["items"] if row["id"] == "job-admin-img")
    assert item["providerTaskId"] == "pt-img-1"
    assert item["provider"] == "yinghe"
    assert "stale" in item and "durationSeconds" in item

    by_kind = client.get("/api/admin/jobs?kind=video").json()
    assert all(row["kind"] == "video" for row in by_kind["items"])
    by_status = client.get("/api/admin/jobs?status=failed").json()
    assert all(row["status"] == "failed" for row in by_status["items"])
    by_query = client.get("/api/admin/jobs?q=pt-vid-1").json()
    assert [row["id"] for row in by_query["items"]] == ["job-admin-vid"]
    first_page = client.get("/api/admin/jobs?page=1&page_size=1").json()
    assert len(first_page["items"]) == 1 and first_page["total"] == first_page["total"]


def test_admin_job_sync_requires_provider_task_id(client) -> None:
    _insert_job("job-sync-no-task", status="failed")
    response = client.post("/api/admin/jobs/job-sync-no-task/sync")
    assert response.status_code == 422


def test_admin_job_sync_marks_failed_from_provider(client, monkeypatch) -> None:
    from app.admin_routes import job_management

    _insert_job("job-sync-fail", status="running", provider_task_id="pt-fail")

    async def fake_query(kind: str, task_id: str, provider: str | None = None, *, request=None) -> dict:
        return {"status": "FAILED", "failReason": "内容审核未通过"}

    monkeypatch.setattr(job_management, "query_provider_task", fake_query)
    response = client.post("/api/admin/jobs/job-sync-fail/sync")
    assert response.status_code == 200
    assert response.json()["action"] == "failed"
    row = _job_row("job-sync-fail")
    assert row["status"] == "failed"
    assert "内容审核未通过" in row["error"]


@pytest.mark.parametrize("provider_result", [{"status": "SUCCESS"}, {"status": "Ready"}, {"task_status": "succeed"}, {"status": "completed"}])
def test_admin_job_sync_recovers_success_result(client, monkeypatch, provider_result) -> None:
    from app.admin_routes import job_management

    job_id = "job-sync-recover-" + next(iter(provider_result.values()))
    _insert_job(job_id, status="failed", provider_task_id="pt-success")

    async def fake_query(kind: str, task_id: str, provider: str | None = None, *, request=None) -> dict:
        return {**provider_result, "progress": 100}

    async def fake_store(job, data: dict) -> dict:
        return {"provider": "yinghe", "providerTaskId": job.provider_task_id, "urls": ["https://cdn.example.com/a.png"], "usage": {}}

    monkeypatch.setattr(job_management, "query_provider_task", fake_query)
    monkeypatch.setattr(job_management, "store_provider_result", fake_store)
    response = client.post(f"/api/admin/jobs/{job_id}/sync")
    assert response.status_code == 200
    assert response.json()["action"] == "recovered"
    row = _job_row(job_id)
    assert row["status"] == "succeeded"
    assert row["progress"] == 100


def test_admin_job_sync_resumes_orphan_running_at_provider(client, monkeypatch) -> None:
    from types import SimpleNamespace

    from app.admin_routes import job_management

    _insert_job("job-sync-resume", status="running", provider_task_id="pt-running")

    async def fake_query(kind: str, task_id: str, provider: str | None = None, *, request=None) -> dict:
        return {"status": "RUNNING", "progress": 40}

    class FakeManager:
        def is_active(self, _job_id: str) -> bool:
            return False

        async def resume_one(self, job_id: str, _runner) -> object:
            return SimpleNamespace(id=job_id)

    monkeypatch.setattr(job_management, "query_provider_task", fake_query)
    monkeypatch.setattr(job_management, "job_manager", FakeManager())
    response = client.post("/api/admin/jobs/job-sync-resume/sync")
    assert response.status_code == 200
    body = response.json()
    assert body["action"] == "resumed"
    assert body["providerStatus"] == "RUNNING"


def test_provider_task_id_and_redacted_wire_request_survive_reload(client):
    from app.jobs import JobManager

    job_id = "job-provider-task-durable"
    _insert_job(job_id, kind="video", status="running")

    async def exercise():
        manager = JobManager()
        job = await manager.get(job_id)
        await manager.record_provider_request(job, {"prompt": "subject", "images": ["https://cdn.test/original.jpg?token=secret"]})
        await manager.set_provider_task(job, "yinghe", "provider-task-1")
        restored = await JobManager().get(job_id)
        assert restored.provider == "yinghe"
        assert restored.provider_task_id == "provider-task-1"
        assert restored.request["_providerRequest"]["images"] == ["https://cdn.test/original.jpg?token=***"]

    asyncio.run(exercise())


def test_confirmed_recovery_updates_usage_without_counting_the_same_call_twice(client):
    from sqlalchemy import select

    from app.database import session_factory
    from app.jobs import JobManager
    from app.models import TokenUsageModel

    job_id = "job-recover-existing-usage"
    _insert_job(job_id, kind="video", status="failed", provider_task_id="pt-existing-usage")

    async def exercise():
        manager = JobManager()
        job = await manager.get(job_id)
        job.result = {"provider": "yinghe", "providerTaskId": "pt-existing-usage", "usage": {"total_tokens": 12}}
        await manager._persist_asset(job)
        await manager.finalize_success(job, {**job.result, "usage": {"total_tokens": 24}})
        await manager.finalize_success(job, job.result)
        async with session_factory() as session:
            rows = (await session.scalars(select(TokenUsageModel).where(TokenUsageModel.generation_job_id == job_id))).all()
            assert len(rows) == 1
            assert rows[0].total_tokens == 24
        assert (await manager.get(job_id)).status == "succeeded"

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("snapshot", "status", "message"),
    [
        ({"_provider": "retired-provider"}, 422, "不受支持"),
        ({"_provider": "yinghe", "_modelGateway": True}, 502, "历史模型网关已退役"),
    ],
)
def test_admin_sync_rejects_unavailable_source_before_query(client, monkeypatch, snapshot, status, message):
    from app.admin_routes import job_management
    from app.database import session_factory
    from app.models import GenerationJobModel

    monkeypatch.delenv("MODEL_GATEWAY_URL", raising=False)
    job_id = f"unavailable-admin-sync-{status}"
    _insert_job(job_id, kind="video", status="failed", provider_task_id="original-task")

    async def prepare():
        async with session_factory() as db:
            job = await db.get(GenerationJobModel, job_id)
            job.provider = None
            job.request = snapshot
            await db.commit()

    async def forbidden(*args, **kwargs):
        pytest.fail("Unavailable source must not reach the query adapter")

    asyncio.run(prepare())
    monkeypatch.setattr(job_management, "query_provider_task", forbidden)
    response = client.post(f"/api/admin/jobs/{job_id}/sync")
    assert response.status_code == status
    assert message in response.json()["detail"]
    assert _job_row(job_id)["status"] == "failed"
