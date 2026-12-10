import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api import generation_queries
from app.job_runtime.public_response import public_status
from app.job_runtime.state import Job


@pytest.mark.parametrize(
    ("kind", "public"),
    [
        ("image", {"urls": ["archived"], "thumbnailUrls": ["tiny"]}),
        ("video", {"assetId": "a", "videoUrl": "archived", "coverUrl": None, "duration": 5}),
        ("storyboard_line", {"scenePrompt": "scene", "shotPrompt": "shot", "digitalHumanIds": []}),
        ("ass_outline", {"taskId": "t", "storyBibleVersion": "v1"}),
        ("general_outline", {"taskId": "t"}),
        ("ass_segment_retry", {"taskId": "t", "sceneIndex": 0, "shotStart": 1, "shotCount": 2}),
        ("chat", {"sessionId": "c"}),
        ("prompt_optimization", {"optimizationTaskId": "p"}),
        ("export", {"exportId": "e", "archiveUrl": "original"}),
        ("mv_export", {"exportId": "e", "archiveUrl": "movie", "archiveSize": 10}),
        ("billing_reconcile", {"processed": 2, "priced": 1, "failed": 0, "expired": 1}),
        ("legacy", {}),
    ],
)
def test_user_result_and_internal_snapshot_have_separate_contracts(kind, public):
    internal = {**public, "sourceUrl": "private-source", "usage": {"platformBilling": {"sensitive": True}}, "providerTaskId": "upstream"}
    job = Job(id="job", kind=kind, status="succeeded", provider_task_id="upstream", idempotency_key="private", result=internal)
    assert job.public()["result"] == public_status(job)["result"] == public
    assert "provider_task_id" not in job.public() and "idempotency_key" not in job.public()
    assert job.cache_snapshot()["result"] == internal
    assert job.cache_snapshot()["idempotency_key"] == "private"


@pytest.mark.asyncio
async def test_sse_observes_automatic_reconciliation_until_real_terminal_state(client, monkeypatch):
    from sqlalchemy import select

    from app.database import session_factory
    from app.models import GenerationJobModel, UserModel

    async with session_factory() as db:
        owner = await db.scalar(select(UserModel).where(UserModel.username == "admin"))
        jid = "public-status-sse"
        db.add(GenerationJobModel(id=jid, kind="video", user_id=owner.id, status="failed", provider="all-in-one", provider_task_id="old", phase="manual_review"))
        await db.commit()
        user = SimpleNamespace(id=owner.id)

    monkeypatch.setattr(generation_queries, "stream_session_active", AsyncMock(return_value=True))
    request = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))
    async with session_factory() as db:
        stream = await generation_queries.generation_events(jid, request, user, db)
    events = stream.body_iterator
    first = json.loads((await anext(events)).split("data:", 1)[1])
    assert (first["job"]["status"], first["job"]["phase"]) == ("running", "auto_reconciling")
    async with session_factory() as db:
        row = await db.get(GenerationJobModel, jid)
        row.status = row.phase = "succeeded"
        row.result = {"videoUrl": "output", "sourceUrl": "private"}
        await db.commit()
    last = json.loads((await anext(events)).split("data:", 1)[1])
    assert last["job"]["result"] == {"videoUrl": "output"}
    with pytest.raises(StopAsyncIteration):
        await anext(events)


@pytest.mark.asyncio
async def test_state_projection_preserves_historical_decisions_and_filters_owner(client, monkeypatch):
    from sqlalchemy import select

    from app import redis_store
    from app.database import session_factory
    from app.job_runtime.state import job_from_row
    from app.job_runtime.status_reads import read_job, read_statuses
    from app.models import GenerationJobModel, UserModel, utcnow

    ignored = {"internal": "x" * 8192}
    cases = [
        {"kind": "video", "status": "queued", "request": ignored},
        {"kind": "image", "status": "queued", "phase": ""},
        {"kind": "video", "status": "failed", "provider": "all-in-one", "provider_task_id": "t", "request": {"_verifiedFailureTaskId": "t"}},
        {"kind": "video", "status": "failed", "provider": "all-in-one", "provider_task_id": "t", "request": {"_adminRetryOverride": {"platformTaskId": "t"}}},
        {
            "kind": "video",
            "status": "failed",
            "provider": "all-in-one",
            "provider_task_id": "t",
            "request": {"_providerTerminalResponse": {"id": "t", "status": "ERROR", **ignored}},
        },
        {"kind": "video", "status": "failed", "provider": "all-in-one", "provider_task_id": "t", "request": {"_providerTerminalResponse": {"id": "other", "status": "ERROR"}}},
        {"kind": "video", "status": "failed", "request": {"_providerSubmissionResponse": {"videoCreateOutcome": "failed"}}},
        {"kind": "video", "status": "failed", "phase": "manual_review", "idempotency_key": "k", "request": {"_provider": "all-in-one"}},
        {"kind": "image", "status": "failed", "provider_task_id": "p", "error": "查询生成状态连续失败"},
        {"kind": "image", "status": "succeeded", "result": {"urls": ["archived"], "thumbnailUrls": None, **ignored}},
    ]
    for review in (None, True, False, "false", "pending", "", 0, 1, [], [True], {}, {"review": False}):
        cases.append(
            {
                "kind": "video",
                "status": "failed",
                "provider": "all-in-one",
                "provider_task_id": "t",
                "request": {"_providerTerminalResponse": {"id": "t", "status": "ERROR", "requires_reconciliation": review}},
            }
        )
    for identity in ({"_providerTerminalResponse": {"id": 123, "status": "FAILED"}}, {"_verifiedFailureTaskId": 123}, {"_adminRetryOverride": {"platformTaskId": 123}}):
        cases.append({"kind": "video", "status": "failed", "provider": "all-in-one", "provider_task_id": "123", "request": identity})
    forbid_write = AsyncMock()
    monkeypatch.setattr(redis_store.redis, "set", forbid_write)
    monkeypatch.setattr(redis_store.redis, "publish", forbid_write)
    async with session_factory() as db:
        owner = await db.scalar(select(UserModel).where(UserModel.username == "admin"))
        records = [GenerationJobModel(id=f"projection-case-{i}", user_id=owner.id, **values) for i, values in enumerate(cases)]
        removed = GenerationJobModel(id="projection-removed", user_id=owner.id, kind="image", deleted_at=utcnow())
        db.add_all([*records, removed])
        await db.commit()
        expected = {r.id: job_from_row(r).public() for r in records}
        ids = [*expected, removed.id]
        rows = await read_statuses(db, owner.id, ids, detailed=True)
        assert {row["id"]: row for row in rows} == expected
        assert await read_statuses(db, "other", ids) == []
        for _ in range(2):
            assert await read_job(records[-1].id, owner.id) == expected[records[-1].id]
    forbid_write.assert_not_awaited()


def test_historical_errors_are_redacted_after_state_classification(client):
    import asyncio

    from sqlalchemy import select

    from app.database import session_factory
    from app.models import GenerationJobModel, ProjectModel, ProjectTaskModel, UserModel

    raw = "上游状态暂不可用 https://media.invalid/f?X-OSS-Signature=synthetic-signature Bearer synthetic-token " + "x" * 2100 + " 核查原任务"
    jid, task_id = "historical-error-image", "historical-error-task"

    async def insert():
        async with session_factory() as db:
            owner = await db.scalar(select(UserModel.id).where(UserModel.username == "admin"))
            project = ProjectModel(id="historical-error-project", user_id=owner, name="historical error")
            db.add(project)
            await db.flush()
            db.add(ProjectTaskModel(id=task_id, title="test", project_id=project.id))
            await db.flush()
            db.add(GenerationJobModel(id=jid, user_id=owner, project_task_id=task_id, kind="image", status="failed", phase="failed", provider_task_id="original", error=raw))
            await db.commit()

    asyncio.run(insert())
    detail = client.get(f"/api/generations/{jid}").json()
    batch = client.post("/api/generations/status", json={"ids": [jid]}).json()
    active = client.get(f"/api/tasks/{task_id}/generations/active").json()
    for result in (detail, batch[0], active[0]):
        assert result["phase"] == "manual_review" and result["error"].startswith("上游状态暂不可用")
        assert "synthetic-signature" not in result["error"] and "synthetic-token" not in result["error"]
    assert detail["retryAllowed"] is False

    async def stored():
        async with session_factory() as db:
            return (await db.get(GenerationJobModel, jid)).error

    assert asyncio.run(stored()) == raw
