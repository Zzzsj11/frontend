"""Compact creation must be one attributed, idempotent admission transaction."""

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app import storyboard_batch
from app.database import session_factory
from app.models import GenerationJobModel, ProjectTaskModel


@pytest.mark.asyncio
@pytest.mark.parametrize("model_name", ["doubao-seedance-2.0-all-in-one", "minimax-h3-all-in-one"])
async def test_random_batch_is_replayable_and_matches_manual_submission(client, monkeypatch, model_name):
    monkeypatch.setattr(storyboard_batch, "settings", replace(storyboard_batch.settings, job_execution_mode="worker"))
    project = client.post("/api/projects", json={"name": "compact admission"}).json()["id"]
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
        assert all(row.request["_provider"] == "all-in-one" and row.request["_compiledPrompt"] for row in rows)
        assert await db.scalar(select(func.count()).select_from(ProjectTaskModel).where(ProjectTaskModel.project_id == project)) == 2
    # The legacy request for an accepted line resolves to its original work order.
    replay_video = client.post("/api/generations/videos", json={**original, "request_id": request_id})
    assert replay_video.status_code == 202, replay_video.text
    assert replay_video.json()["id"] == rows[0].id
