"""Submission replay must not create another paid video job or consume quota."""

import sqlite3
from unittest.mock import AsyncMock

import pytest
from conftest import TEST_DB


@pytest.fixture
def video_submission(client, monkeypatch):
    from app import usage_quota
    from app.api import images as images_api
    from app.api import videos as videos_api
    from app.jobs import jobs

    dispatch = AsyncMock()
    quota = AsyncMock(return_value=1)
    balance = AsyncMock(return_value={})
    monkeypatch.setattr(jobs, "dispatch", dispatch)
    monkeypatch.setattr(images_api, "consume_daily_quota", quota)  # image requests
    monkeypatch.setattr(usage_quota, "consume_daily_quota", quota)  # video admission
    monkeypatch.setattr(videos_api, "ensure_video_batch_balance", balance)
    project = client.post("/api/projects", json={"name": "video-replay-test"}).json()
    task = client.post(
        f"/api/projects/{project['id']}/storyboards/general/random",
        json={"genre": "流行歌曲", "empty_shot_count": 1, "character_shot_count": 0, "total_duration": 5, "video_model": "doubao-seedance-2.0-all-in-one"},
    ).json()
    body = {
        "prompt": "公园里的树叶随风摇动",
        "duration": 5,
        "model": "doubao-seedance-2.0-all-in-one",
        "project_task_id": task["taskId"],
        "storyboard_line_id": task["lines"][0]["id"],
        "request_id": "intent-first",
    }
    yield body, dispatch, quota, balance
    client.delete(f"/api/projects/{project['id']}")


def set_status(jid, status):
    with sqlite3.connect(TEST_DB) as db:
        db.execute("UPDATE generation_jobs SET status=? WHERE id=?", (status, jid))


def test_batch_shares_model_and_identity_reads_and_replays_after_provider_disabled(client, video_submission):
    from sqlalchemy import event
    from test_multi_user import create_and_login_user

    from app.database import engine

    _, dispatch, quota, balance = video_submission
    _, headers = create_and_login_user(client, "batch-model-projection")
    model = "doubao-seedance-2.0-all-in-one"
    items = [{"request_id": f"batch-fixture-{i}", "prompt": "树木", "duration": 5, "model": model, "image_urls": ["https://media.example.test/reference.png"]} for i in range(10)]
    selected = []

    def capture(_conn, _cur, sql, *_):
        normalized = " ".join(sql.split())
        if normalized.startswith("SELECT") and ("FROM ai_models JOIN ai_providers" in normalized or "FROM digital_humans" in normalized):
            selected.append(normalized)

    def submit():
        return client.post("/api/generations/videos/batch", headers=headers, json={"items": items})

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        first = submit()
        assert first.status_code == 202, first.text
        assert len(selected) == 2 and "FROM ai_models JOIN ai_providers" in selected[0]
        model_columns = selected[0].split(" FROM ", 1)[0]
        for column in ("ai_models.code", "ai_models.modality", "ai_models.provider_model_id", "ai_models.capabilities", "ai_models.user_visible", "ai_providers.code"):
            assert column in model_columns
        for unused in (".base_url", ".name", ".is_default", ".sort_order", ".status", ".created_at", ".updated_at", ".deleted_at"):
            assert unused not in model_columns
        assert selected[1].startswith("SELECT digital_humans.avatar_url, digital_humans.avatar_thumbnail_url FROM digital_humans")
        ids = [job["id"] for job in first.json()["jobs"]]
        assert len(set(ids)) == 10
        with sqlite3.connect(TEST_DB) as db:
            provider, status = db.execute("SELECT p.id, p.status FROM ai_providers p JOIN ai_models m ON m.provider_id=p.id WHERE m.code=?", (model,)).fetchone()
            db.execute("UPDATE ai_providers SET status='disabled' WHERE id=?", (provider,))
        try:
            selected.clear()
            replay = submit()
            assert replay.status_code == 202 and [job["id"] for job in replay.json()["jobs"]] == ids
            assert selected == []
            items[0]["request_id"] = "new-after-provider-disabled"
            assert submit().status_code == 422
            assert dispatch.await_count == 10 and quota.await_count == balance.await_count == 1
        finally:
            with sqlite3.connect(TEST_DB) as db:
                db.execute("UPDATE ai_providers SET status=? WHERE id=?", (status, provider))
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)


def test_batch_replay_reuses_active_and_finished_job_without_dispatch_or_quota(client, video_submission):
    body, dispatch, quota, balance = video_submission
    first = client.post("/api/generations/videos/batch", json={"items": [body]})
    assert first.status_code == 202, first.text
    jid = first.json()["jobs"][0]["id"]
    for state in ("queued", "succeeded"):
        set_status(jid, state)
        replay = client.post("/api/generations/videos/batch", json={"items": [body]})
        assert replay.status_code == 202, replay.text
        assert replay.json()["jobs"][0]["id"] == jid
    assert dispatch.await_count == quota.await_count == balance.await_count == 1
    conflict = client.post("/api/generations/videos", json={**body, "prompt": "changed input"})
    assert conflict.status_code == 409
    # A deliberate new version after completion is allowed.
    new = client.post("/api/generations/videos", json={**body, "request_id": "intent-new"})
    assert new.status_code == 202 and new.json()["id"] != jid
    assert dispatch.await_count == quota.await_count == 2
    replay_old = client.post("/api/generations/videos", json=body)
    assert replay_old.status_code == 202 and replay_old.json()["id"] == jid
    assert dispatch.await_count == quota.await_count == 2


def test_active_same_parameters_reused_and_different_parameters_conflict(client, video_submission):
    body, dispatch, quota, _ = video_submission
    first = client.post("/api/generations/videos", json=body).json()
    second = client.post("/api/generations/videos", json={**body, "request_id": "another-tab"})
    assert second.status_code == 202 and second.json()["id"] == first["id"]
    conflict = client.post("/api/generations/videos", json={**body, "request_id": "different", "prompt": "another scene"})
    assert conflict.status_code == 409
    assert dispatch.await_count == quota.await_count == 1


def test_latest_intent_controls_restore_without_erasing_older_paid_jobs(client, video_submission):
    body, _, _, _ = video_submission
    old = client.post("/api/generations/videos", json=body).json()["id"]
    set_status(old, "succeeded")
    new = client.post("/api/generations/videos", json={**body, "request_id": "new-version"}).json()["id"]
    set_status(old, "running")  # historical multiple submissions
    active = client.get(f"/api/tasks/{body['project_task_id']}/generations/active").json()
    assert [item["id"] for item in active] == [new]
    set_status(new, "succeeded")
    assert client.get(f"/api/tasks/{body['project_task_id']}/generations/active").json() == []
    with sqlite3.connect(TEST_DB) as db:
        assert db.execute("SELECT status FROM generation_jobs WHERE id=?", (old,)).fetchone()[0] == "running"


def test_uncertain_legacy_timeout_is_not_treated_as_safe_to_resubmit(client, video_submission):
    body, dispatch, quota, _ = video_submission
    jid = client.post("/api/generations/videos", json=body).json()["id"]
    with sqlite3.connect(TEST_DB) as db:
        db.execute(
            "UPDATE generation_jobs SET status='failed',phase='failed',provider_task_id='original-platform-job',error='等待超过2小时，请核查原任务；未重新提交' WHERE id=?", (jid,)
        )
    replay = client.post("/api/generations/videos", json={**body, "request_id": "another-intent"})
    assert replay.status_code == 409
    assert "自动核对" in replay.text
    active = client.get(f"/api/tasks/{body['project_task_id']}/generations/active").json()
    assert active[0]["phase"] == "auto_reconciling"
    assert dispatch.await_count == quota.await_count == 1


def test_sd20_identity_defaults_to_person_asset_mode_and_is_idempotent(client, video_submission, monkeypatch):
    import json

    from app.api import videos as videos_api

    body, dispatch, quota, _ = video_submission
    monkeypatch.setattr(videos_api, "_identity_reference_indices", AsyncMock(return_value={1}))
    body = {**body, "image_urls": ["https://example.com/identity.png"]}
    first = client.post("/api/generations/videos", json=body)
    assert first.status_code == 202, first.text
    again = client.post("/api/generations/videos", json=body)
    assert again.json()["id"] == first.json()["id"]
    with sqlite3.connect(TEST_DB) as db:
        request = json.loads(db.execute("SELECT request FROM generation_jobs WHERE id=?", (first.json()["id"],)).fetchone()[0])
    assert request["person_asset_mode"] is True
    assert request["person_reference_indices"] == [1]
    assert request["_submissionInput"]["person_asset_mode"] is True
    assert dispatch.await_count == quota.await_count == 1


def test_manual_review_release_is_audited_and_allows_new_intent(client, video_submission):
    body, dispatch, quota, _ = video_submission
    jid = client.post("/api/generations/videos", json=body).json()["id"]
    with sqlite3.connect(TEST_DB) as db:
        db.execute("UPDATE generation_jobs SET status='failed',phase='manual_review' WHERE id=?", (jid,))
    snapshot = client.post("/api/generations/status", json={"ids": [jid]}).json()[0]
    assert snapshot["phase"] == "manual_review" and not snapshot["retryAllowed"]
    assert client.post("/api/generations/videos", json={**body, "request_id": "blocked"}).status_code == 409
    url = f"/api/admin/jobs/{jid}/release-review"
    assert client.post(url, json={"reason": "平台确认未受理", "confirmed_not_accepted": False}).status_code == 422
    assert client.post(url, json={"reason": "平台确认未受理", "confirmed_not_accepted": True}).status_code == 200
    assert client.get(f"/api/generations/{jid}").json()["retryAllowed"]
    assert client.post(url, json={"reason": "平台确认未受理", "confirmed_not_accepted": True}).status_code == 409
    assert any(x["action"] == "job.release_review" and x["targetId"] == jid for x in client.get("/api/admin/audit-logs").json()["items"])
    new = client.post("/api/generations/videos", json={**body, "request_id": "after-release"})
    assert new.status_code == 202 and new.json()["id"] != jid
    assert dispatch.await_count == quota.await_count == 2


def test_release_rejects_accepted_and_running_jobs(client, video_submission):
    body, _, _, _ = video_submission
    jid = client.post("/api/generations/videos", json=body).json()["id"]
    url = f"/api/admin/jobs/{jid}/release-review"
    payload = {"reason": "平台核查测试证据", "confirmed_not_accepted": True}
    assert client.post(url, json=payload).status_code == 409
    with sqlite3.connect(TEST_DB) as db:
        db.execute("UPDATE generation_jobs SET status='failed',phase='manual_review',provider_task_id='accepted' WHERE id=?", (jid,))
    assert client.post(url, json=payload).status_code == 409
    created = client.post("/api/admin/users", json={"username": "review-unprivileged", "password": "test-review-secure-123"}).json()
    login = client.post("/api/auth/login", json={"username": "review-unprivileged", "password": "test-review-secure-123"}).json()
    changed = client.post(
        "/api/auth/change-password",
        headers={"Authorization": f"Bearer {login['accessToken']}"},
        json={"current_password": "test-review-secure-123", "new_password": "test-review-secure-456"},
    ).json()
    assert client.post(url, json=payload, headers={"Authorization": f"Bearer {changed['accessToken']}"}).status_code == 403
    client.delete(f"/api/admin/users/{created['id']}")


def test_scene_image_replay_compares_input_before_upload(client, video_submission, monkeypatch):
    from app.api import images as images_api

    body, dispatch, quota, _ = video_submission
    upload = AsyncMock(return_value="https://example.test/stored.png")
    monkeypatch.setattr(images_api, "store_inline_reference", upload)
    image = {
        "purpose": "scene",
        "prompt": "cup",
        "images": ["data:image/png;base64,YQ=="],
        "project_task_id": body["project_task_id"],
        "storyboard_line_id": body["storyboard_line_id"],
    }
    first = client.post("/api/generations/images", json=image)
    assert first.status_code == 202, first.text
    assert client.post("/api/generations/images", json=image).json()["id"] == first.json()["id"]
    assert client.post("/api/generations/images", json={**image, "prompt": "other"}).status_code == 409
    assert upload.await_count == dispatch.await_count == quota.await_count == 1


def test_platform_review_blocks_new_intent_and_preserves_original_batches(client, video_submission, monkeypatch):
    import asyncio

    from app import all_in_one
    from app.jobs import jobs

    body, dispatch, quota, _ = video_submission
    headers = {"X-Agent-Name": "code-agent", "X-Agent-Run-Id": "review-agent", "X-Test-Run-Id": "review-suite"}
    jid = client.post("/api/generations/videos", json=body, headers=headers).json()["id"]
    with sqlite3.connect(TEST_DB) as db:
        db.execute("UPDATE generation_jobs SET provider='all-in-one',provider_task_id='original-job' WHERE id=?", (jid,))
    projection = {
        "id": "original-job",
        "status": "failed",
        "requires_reconciliation": True,
        "error": "Submission outcome uncertain",
        "billing": {"status": "pending_reconciliation"},
    }
    monkeypatch.setattr(all_in_one, "query_task", AsyncMock(return_value=all_in_one.normalized_task(projection)))

    async def worker():
        await jobs.run_claimed(await jobs.get(jid), all_in_one.resume)

    asyncio.run(worker())
    status = client.get("/api/generations/" + jid).json()
    assert status["phase"] == "auto_reconciling" and not status["retryAllowed"]
    assert client.post("/api/generations/videos", json={**body, "request_id": "different-intent"}).status_code == 409
    assert dispatch.await_count == quota.await_count == 1
    with sqlite3.connect(TEST_DB) as db:
        assert db.execute("SELECT agent_run_id,test_run_id FROM token_usage_records WHERE generation_job_id=?", (jid,)).fetchall() == [("review-agent", "review-suite")]


def test_admin_bulk_release_keeps_platform_orders_locked_until_explicit_override(client, video_submission, monkeypatch):
    from app import all_in_one

    body, dispatch, quota, _ = video_submission
    jid = client.post("/api/generations/videos", json=body).json()["id"]
    with sqlite3.connect(TEST_DB) as db:
        db.execute("UPDATE generation_jobs SET status='failed',phase='auto_reconciling' WHERE id=?", (jid,))
    username = client.get("/api/auth/me").json()["username"]
    bulk_url = "/api/admin/jobs/release-user-video-reviews"
    payload = {"username": username, "reason": "按原幂等键核查未找到平台工单", "confirmed_not_accepted": True}
    assert client.post(bulk_url, json={**payload, "username": "different-customer"}).json()["released"] == 0
    assert client.post(bulk_url, json=payload).json()["released"] == 1
    assert client.get(f"/api/generations/{jid}").json()["retryAllowed"]
    with sqlite3.connect(TEST_DB) as db:
        db.execute("UPDATE generation_jobs SET provider='all-in-one',provider_task_id='platform-review',phase='auto_reconciling' WHERE id=?", (jid,))
    assert client.post(bulk_url, json=payload).json()["released"] == 0

    platform = {"id": "platform-review", "kind": "video", "status": "FAILED", "requires_reconciliation": True, "provider_task_id": "supplier-running"}
    monkeypatch.setattr(all_in_one, "query_task", AsyncMock(return_value=platform))
    override = f"/api/admin/jobs/{jid}/allow-retry-with-uncertain-supplier"
    decision = {"reason": "管理员确认可重提，原费用继续核查", "acknowledge_possible_duplicate": True}
    assert client.post(override, json={**decision, "acknowledge_possible_duplicate": False}).status_code == 422
    assert client.post(override, json=decision).status_code == 409
    platform["provider_task_id"] = None
    accepted = client.post(override, json=decision)
    assert accepted.status_code == 200, accepted.text
    assert client.get(f"/api/generations/{jid}").json()["retryAllowed"]
    assert client.get(f"/api/tasks/{body['project_task_id']}/generations/active").json() == []
    assert dispatch.await_count == quota.await_count == 1
