"""Owned, persisted shot selections coexist with account defaults and durable replays."""

import json
import sqlite3
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from conftest import TEST_DB
from test_multi_user import create_and_login_user

from app import generation_preferences
from app.jobs import jobs

SEEDANCE = "doubao-seedance-2.0-all-in-one"
WAN = "wan3.0-video-all-in-one"
ENDPOINT = "/api/generations/videos"


@pytest.fixture
def shots(client, monkeypatch):
    user_id, headers = create_and_login_user(client, "shot-" + uuid4().hex[:12])
    project = client.post("/api/projects", headers=headers, json={"name": "saved-model-test"}).json()
    result = client.post(
        f"/api/projects/{project['id']}/storyboards/general/random",
        headers=headers,
        json={"genre": "流行歌曲", "empty_shot_count": 2, "character_shot_count": 0, "total_duration": 10, "video_model": SEEDANCE},
    )
    assert result.status_code == 201, result.text
    task = result.json()
    bodies = [
        dict(
            project_task_id=task["taskId"],
            storyboard_line_id=line["id"],
            request_id="saved-" + line["id"],
            prompt="风吹过山谷",
            duration=5,
            model=SEEDANCE,
            use_saved_shot_model=True,
        )
        for line in task["lines"]
    ]
    preference = {"model": WAN, "channel": None}
    assert client.put("/api/generation-preferences/video", headers=headers, json=preference).status_code == 200
    catalog = AsyncMock(return_value={"channels": [{"channel": "runninghub", "available": True}]})
    monkeypatch.setattr(generation_preferences, "fetch_channels", catalog)
    monkeypatch.setattr(jobs, "dispatch", AsyncMock())
    return headers, bodies, catalog, user_id


def set_options(body, options):
    with sqlite3.connect(TEST_DB) as db:
        db.execute("update storyboard_lines set shot_options=? where id=?", (json.dumps(options), body["storyboard_line_id"]))


def snapshot(job_id):
    with sqlite3.connect(TEST_DB) as db:
        return json.loads(db.execute("select request from generation_jobs where id=?", (job_id,)).fetchone()[0])


def test_mixed_batch_preserves_saved_and_requested_routes(client, shots):
    headers, (saved, ordinary), catalog, _ = shots
    ordinary = {**ordinary, "use_saved_shot_model": False, "model": WAN, "channel": "runninghub", "require_requested_route": True}
    batch = {"items": [saved, ordinary]}
    result = client.post(ENDPOINT + "/batch", headers=headers, json=batch)
    assert result.status_code == 202, result.text
    ids = [job["id"] for job in result.json()["jobs"]]
    assert [(snapshot(j)["model"], snapshot(j)["channel"]) for j in ids] == [(SEEDANCE, None), (WAN, "runninghub")]
    assert "use_saved_shot_model" not in snapshot(ids[1])["_originalSubmissionInput"]
    assert client.get("/api/generation-preferences", headers=headers).json()["video"] == {"model": WAN, "channel": None}
    catalog.assert_awaited_once()
    set_options(saved, {"videoModel": WAN})
    catalog.side_effect = AssertionError("a replay must not query channels")
    replay = client.post(ENDPOINT + "/batch", headers=headers, json=batch)
    assert [job["id"] for job in replay.json()["jobs"]] == ids
    assert client.post(ENDPOINT, headers=headers, json={**saved, "use_saved_shot_model": False}).status_code == 409


def test_locked_submission_rejects_mismatches_and_reuses_catalog(client, shots):
    headers, (first, second), catalog, _ = shots
    assert client.post(ENDPOINT, headers=headers, json={**first, "project_task_id": "wrong"}).status_code == 422
    assert client.post(ENDPOINT, headers=headers, json={**first, "project_task_id": None}).status_code == 422
    assert client.post(ENDPOINT, headers=headers, json={**first, "model": WAN}).status_code == 409
    assert client.post(ENDPOINT, headers=headers, json={**first, "channel": "runninghub", "require_requested_route": True}).status_code == 409
    _, outsider = create_and_login_user(client, "other-" + uuid4().hex[:12])
    assert client.post(ENDPOINT, headers=outsider, json=first).status_code == 404
    for body in (first, second):
        set_options(body, {"videoModel": SEEDANCE, "channel": "runninghub"})
    assert client.post(ENDPOINT, headers=headers, json={**first, "channel": "different"}).status_code == 409
    result = client.post(ENDPOINT + "/batch", headers=headers, json={"items": [first, {**second, "channel": "runninghub", "require_requested_route": True}]})
    assert result.status_code == 202, result.text
    assert all(snapshot(job["id"])["channel"] == "runninghub" for job in result.json()["jobs"])
    catalog.assert_awaited_once()


def test_saved_unavailable_channel_fails_atomically(client, shots):
    headers, (first, second), _, user_id = shots
    set_options(second, {"videoModel": SEEDANCE, "channel": "missing"})
    assert client.post(ENDPOINT + "/batch", headers=headers, json={"items": [first, second]}).status_code == 422
    with sqlite3.connect(TEST_DB) as db:
        assert db.execute("select count(*) from generation_jobs where user_id=? and kind='video'", (user_id,)).fetchone()[0] == 0


def test_legacy_task_selection_respects_line_auto_override(client, shots):
    headers, (first, second), catalog, _ = shots
    with sqlite3.connect(TEST_DB) as db:
        db.execute("update project_tasks set storyboard_config=? where id=?", (json.dumps({"video_model": SEEDANCE, "channel": "runninghub"}), first["project_task_id"]))
    set_options(first, {})
    set_options(second, {"channel": None})
    result = client.post(ENDPOINT + "/batch", headers=headers, json={"items": [first, second]})
    assert result.status_code == 202, result.text
    assert [snapshot(item["id"])["channel"] for item in result.json()["jobs"]] == ["runninghub", None]
    catalog.assert_awaited_once()


def test_creation_failure_retry_reuses_original_inputs(client, shots):
    headers, (first, _), _, _ = shots
    accepted = client.post(ENDPOINT, headers=headers, json=first)
    assert accepted.status_code == 202, accepted.text
    original = accepted.json()["id"]
    data = snapshot(original)
    data["_providerSubmissionResponse"] = {"videoCreateOutcome": "failed"}
    with sqlite3.connect(TEST_DB) as db:
        db.execute("update generation_jobs set status='failed', phase='failed', request=? where id=?", (json.dumps(data), original))
    assert client.get(f"/api/generations/{original}", headers=headers).json()["phase"] == "video_create_failed"
    visible = client.get(f"/api/tasks/{first['project_task_id']}/generations/active", headers=headers).json()
    assert any(row["id"] == original and row["phase"] == "video_create_failed" for row in visible)
    set_options(first, {"videoModel": WAN})
    url = f"{ENDPOINT}/{original}/retry?request_id=retry-{original}"
    retried = client.post(url, headers=headers)
    assert retried.status_code == 202, retried.text
    job_id = retried.json()["id"]
    assert job_id != original
    assert snapshot(job_id)["_submissionInput"] == data["_submissionInput"]
    assert client.post(url, headers=headers).json()["id"] == job_id
    _, outsider = create_and_login_user(client, "other-" + uuid4().hex[:12])
    assert client.post(url, headers=outsider).status_code == 404
