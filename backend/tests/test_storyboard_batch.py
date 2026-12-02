"""Compact creation must be one attributed, idempotent admission transaction."""

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app import storyboard_batch
from app.database import session_factory
from app.models import GenerationJobModel, ProjectTaskModel


@pytest.fixture
def batch_project(client):
    result = client.post("/api/projects", json={"name": "托管批次验收"})
    result.raise_for_status()
    project_id = result.json()["id"]
    yield project_id
    client.delete(f"/api/projects/{project_id}").raise_for_status()


@pytest.mark.asyncio
@pytest.mark.parametrize("model_name", ["doubao-seedance-2.0-all-in-one", "minimax-h3-all-in-one"])
async def test_random_batch_is_replayable_and_matches_manual_submission(client, monkeypatch, model_name, batch_project):
    monkeypatch.setattr(storyboard_batch, "settings", replace(storyboard_batch.settings, job_execution_mode="worker"))
    project = batch_project
    url = f"/api/projects/{project}/storyboards/general/random?compact=true"
    payload = {"genre": "流行歌曲", "empty_shot_count": 1, "character_shot_count": 1, "group_count": 2, "total_duration": 10, "video_model": model_name}
    key = {"Idempotency-Key": uuid4().hex}
    missing_attribution = client.post(url, json=payload, headers={**key, "X-Agent-Name": ""})
    assert missing_attribution.status_code == 422
    response = client.post(url, json=payload, headers=key)
    assert response.status_code == 201, response.text
    batch = response.json()
    assert batch["serverManaged"] and len(batch["lines"]) == len(batch["tasks"]) == 2
    assert all(not task["lines"] for task in batch["tasks"])
    replay = client.post(url, json=payload, headers=key)
    assert replay.status_code == 201 and replay.json() == batch
    assert client.post(url, json={**payload, "group_count": 3}, headers=key).status_code == 409
    async with session_factory() as db:
        rows = list(await db.scalars(select(GenerationJobModel).where(GenerationJobModel.project_id == project)))
        assert len(rows) == 4
        assert {row.status for row in rows} == {"queued"}
        assert {row.generation_origin for row in rows} == {"agent_test"}
        assert {row.agent_run_id for row in rows} == {client.headers["X-Agent-Run-Id"]}
        assert {row.test_run_id for row in rows} == {client.headers["X-Test-Run-Id"]}
        original = rows[0].request["_originalSubmissionInput"]
        request_id = rows[0].request["request_id"]
        assert all(row.request["_provider"] == "all-in-one" and row.request["prompt"] == row.request["_originalSubmissionInput"]["prompt"] for row in rows)
        assert await db.scalar(select(func.count()).select_from(ProjectTaskModel).where(ProjectTaskModel.project_id == project)) == 2
    # The legacy request for an accepted line resolves to its original work order.
    replay_video = client.post("/api/generations/videos", json={**original, "request_id": request_id})
    assert replay_video.status_code == 202, replay_video.text
    assert replay_video.json()["id"] == rows[0].id


async def test_original_batch_progress_counts_sibling_states_and_excludes_retries(client, monkeypatch, batch_project):
    from app.models import utcnow

    monkeypatch.setattr(storyboard_batch, "settings", replace(storyboard_batch.settings, job_execution_mode="worker"))
    project = batch_project
    url = f"/api/projects/{project}/storyboards/general/random?compact=true"
    payload = {"genre": "流行歌曲", "empty_shot_count": 3, "character_shot_count": 0, "group_count": 2, "total_duration": 15}
    result = client.post(url, headers={"Idempotency-Key": uuid4().hex}, json=payload)
    assert result.status_code == 201, result.text
    task_id = result.json()["tasks"][-1]["taskId"]
    progress = f"/api/tasks/{task_id}/storyboard-batch-progress"
    response = client.get(progress)
    assert response.status_code == 200, response.text
    initial = response.json()
    assert initial["total"] == initial["queued"] == 6 and initial["groupCount"] == 2
    async with session_factory.begin() as db:
        rows = list(await db.scalars(select(GenerationJobModel).where(GenerationJobModel.project_id == project)))
        rows[0].status = "succeeded"
        rows[1].status, rows[1].phase = "failed", "manual_review"
        rows[2].status, rows[2].phase, rows[2].provider_task_id = "failed", "auto_reconciling", "test-original"
        rows[3].status = "cancelled"
        rows[4].deleted_at = utcnow()
        db.add(
            GenerationJobModel(id=uuid4().hex, kind="video", project_id=project, project_task_id=task_id, user_id=rows[0].user_id, storyboard_line_id=rows[0].storyboard_line_id)
        )
    expected = {**initial, "total": 5, "queued": 1, "running": 2, "failed": 1, "succeeded": 1, "reconciling": 1, "needsReview": 1, "terminal": False}
    assert client.get(progress).json() == expected
    # Client-copyable task configuration cannot join this batch.
    copy = client.post(f"/api/projects/{project}/tasks", json={"title": "复制", "storyboard_config": result.json()["storyboardConfig"]})
    copy.raise_for_status()
    assert client.get(f"/api/tasks/{copy.json()['id']}/storyboard-batch-progress").status_code == 404


async def test_custom_batch_progress_recovers_from_outline_failure(client, monkeypatch, batch_project):
    from unittest.mock import AsyncMock

    from app.jobs import jobs
    from app.models import StoryboardLineModel

    monkeypatch.setattr(jobs, "dispatch", AsyncMock())
    project = batch_project
    payload = {
        "genre": "流行歌曲",
        "empty_shot_count": 2,
        "character_shot_count": 0,
        "total_duration": 10,
        "season": "秋",
        "gender": "女",
        "age_group": "青年",
        "visual_style": "电影写实",
    }
    result = client.post(f"/api/projects/{project}/storyboards/general?compact=true", headers={"Idempotency-Key": uuid4().hex}, json=payload)
    assert result.status_code == 201, result.text
    task_id = result.json()["taskId"]
    url = f"/api/tasks/{task_id}/storyboard-batch-progress"
    assert client.get(url).json()["queued"] == 2
    async with session_factory.begin() as db:
        task = await db.get(ProjectTaskModel, task_id)
        task.status = "outline_failed"
        job = await db.scalar(select(GenerationJobModel).where(GenerationJobModel.project_task_id == task_id))
        job.status = "failed"
    progress = client.get(url).json()
    assert progress["failed"] == 2 and progress["terminal"]
    async with session_factory.begin() as db:
        task = await db.get(ProjectTaskModel, task_id)
        task.status = "generating"
        job = await db.get(GenerationJobModel, job.id)
        job.status = "succeeded"
        lines = list(await db.scalars(select(StoryboardLineModel).where(StoryboardLineModel.project_task_id == task.id)))
        lines[0].generation_status = "succeeded"
        lines[1].generation_status = "running"
        db.add(
            GenerationJobModel(
                id=uuid4().hex, kind="storyboard_line", status="running", user_id=job.user_id, project_id=project, project_task_id=task.id, storyboard_line_id=lines[1].id
            )
        )
    progress = client.get(url).json()
    assert progress["succeeded"] == progress["running"] == 1 and not progress["terminal"]
