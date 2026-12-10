from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app import custom_storyboard
from app.custom_storyboard import serve as run_custom_service
from app.database import session_factory
from app.jobs import jobs
from app.models import DailyUsageQuotaModel, GenerationJobModel, ProjectTaskModel
from app.story_bible import exact_durations
from app.storyboards import execution as storyboard_execution
from app.storyboards import general_execution, line_execution


async def test_custom_groups_advance_from_durable_manifests_without_browser(client, monkeypatch):
    owner = client.get("/api/auth/me").json()["id"]
    project = client.post("/api/projects", json={"name": "托管定制分镜"}).json()
    monkeypatch.setattr(jobs, "dispatch", AsyncMock())
    monkeypatch.setattr(custom_storyboard, "PROMPT_ADMISSION_LIMIT", 2)
    outline_calls = []

    async def generate_outline(*, config, selected_humans, on_progress):
        outline_calls.append(config["group_index"])
        shot = {
            "shotType": "empty",
            "outlineScene": "海岸",
            "outlineShot": "日出",
            "requiredCharacterIds": [],
            "intent": "建立",
            "characterAction": "无人",
            "emotionalFocus": "平静",
            "cameraPurpose": "广角",
        }
        return {"shots": [dict(shot, index=index) for index in range(2)], "usageRecords": []}

    monkeypatch.setattr(general_execution, "generate_general_story_outline", generate_outline)
    monkeypatch.setattr(line_execution, "generate_storyboard_line", AsyncMock(return_value={"scenePrompt": "海岸", "shotPrompt": "广角", "digitalHumanIds": [], "usage": {}}))
    url = f"/api/projects/{project['id']}/storyboards/general?compact=true"
    payload = {
        "genre": "流行歌曲",
        "season": "秋",
        "gender": "女",
        "age_group": "青年",
        "visual_style": "电影写实",
        "empty_shot_count": 2,
        "character_shot_count": 0,
        "group_count": 2,
        "total_duration": 10,
    }
    headers = {"Idempotency-Key": str(uuid4())}
    quota = select(func.sum(DailyUsageQuotaModel.usage_count)).where(DailyUsageQuotaModel.user_id == owner, DailyUsageQuotaModel.category == "chat")
    async with session_factory() as db:
        before = await db.scalar(quota) or 0
    result = client.post(url, json=payload, headers=headers)
    assert result.status_code == 201, result.text
    tasks = result.json()["tasks"]
    assert len(tasks) == 2 and all(task["status"] == "outlining" for task in tasks)
    assert client.post(url, json=payload, headers=headers).json()["taskId"] == result.json()["taskId"]
    by_kind = select(GenerationJobModel).where(GenerationJobModel.project_id == project["id"]).order_by(GenerationJobModel.created_at)
    async with session_factory() as db:
        outlines = list(await db.scalars(by_kind.where(GenerationJobModel.kind == "general_outline")))
    for row in outlines:
        await jobs.run_claimed(jobs._from_model(row), storyboard_execution.run_storyboard_job)
    assert sorted(outline_calls) == [1, 2]
    assert await custom_storyboard.admit_custom_lines(owner) == 2
    assert await custom_storyboard.admit_custom_lines(owner) == 0
    for iteration in range(2):
        async with session_factory() as db:
            queued = list(await db.scalars(by_kind.where(GenerationJobModel.kind == "storyboard_line", GenerationJobModel.status == "queued")))
        assert len(queued) == 2
        for row in queued:
            assert row.generation_origin == "agent_test"
            assert row.agent_run_id == client.headers["X-Agent-Run-Id"]
            assert row.test_run_id == client.headers["X-Test-Run-Id"]
            assert row.request["_textSelection"] == outlines[0].request["initialLineModel"]
            await jobs.run_claimed(jobs._from_model(row), storyboard_execution.run_storyboard_job)
        assert await custom_storyboard.admit_custom_lines(owner) == (2 if iteration == 0 else 0)
    async with session_factory() as db:
        assert await db.scalar(quota) == before + 6
        assert set(await db.scalars(select(ProjectTaskModel.status).where(ProjectTaskModel.project_id == project["id"]))) == {"ready"}
        assert len(list(await db.scalars(by_kind))) == 6


def test_hundred_shot_duration_plan_respects_steps_and_ties():
    assert exact_durations(1470, 100, {"durations": {"min": 2, "max": 30}}) == [15] * 70 + [14] * 30
    assert exact_durations(605, 100, {"durationOptions": [4, 6, 8]}) == [8] * 2 + [6] * 98


async def test_inline_recovery_only_reclaims_managed_outlines_after_lease_expires(client):
    from datetime import timedelta

    from app.models import utcnow
    from app.worker_claims import _claim
    from app.worker_queues import MANAGED_STORYBOARD_QUEUE
    from app.worker_recovery import _recover_stale

    provider = f"custom-lease-fixture-{uuid4()}"
    legacy, managed = (str(uuid4()) for _ in range(2))
    async with session_factory.begin() as db:
        db.add_all(
            [
                GenerationJobModel(id=legacy, kind="general_outline", request={"_provider": provider}),
                GenerationJobModel(id=managed, kind="general_outline", request={"_provider": provider, "_managedStoryboard": True}),
            ]
        )
    kinds, providers = ("general_outline",), (provider,)
    first = await _claim(kinds, providers, "first", MANAGED_STORYBOARD_QUEUE)
    assert first.id == managed and first.worker_id == "first"
    assert await _claim(kinds, providers, "second", MANAGED_STORYBOARD_QUEUE) is None
    assert await _recover_stale(kinds, providers, MANAGED_STORYBOARD_QUEUE) == (0, 0)
    async with session_factory.begin() as db:
        row = await db.get(GenerationJobModel, managed)
        row.lease_expires_at = utcnow() - timedelta(seconds=1)
    assert await _recover_stale(kinds, providers, MANAGED_STORYBOARD_QUEUE) == (1, 0)
    recovered = await _claim(kinds, providers, "second", MANAGED_STORYBOARD_QUEUE)
    assert recovered.id == managed and recovered.worker_id == "second" and recovered.attempt == 2
    async with session_factory.begin() as db:
        assert (await db.get(GenerationJobModel, legacy)).status == "queued"
        for job_id in (legacy, managed):
            (await db.get(GenerationJobModel, job_id)).deleted_at = utcnow()


@pytest.mark.parametrize(("other_shot", "expected"), [("succeeded", "partial"), ("failed", "failed")])
async def test_exhausted_last_shot_finishes_group_and_batch(client, other_shot, expected):
    from datetime import timedelta

    from app.models import StoryboardLineModel, utcnow
    from app.worker_queues import MANAGED_STORYBOARD_QUEUE
    from app.worker_recovery import MAX_INTERNAL_ATTEMPTS, _recover_stale

    project = client.post("/api/projects", json={"name": "失租分镜"}).json()
    owner = client.get("/api/auth/me").json()["id"]
    task_id, line_id, provider = (uuid4().hex for _ in range(3))
    async with session_factory.begin() as db:
        db.add(
            ProjectTaskModel(
                id=task_id,
                project_id=project["id"],
                title="失租分镜",
                storyboard_type="general",
                status="generating",
                storyboard_config={"creationBatchId": task_id, "serverManaged": True},
            )
        )
        await db.flush()
        db.add_all(
            [
                StoryboardLineModel(id=uuid4().hex, project_task_id=task_id, generation_status=other_shot),
                StoryboardLineModel(id=line_id, project_task_id=task_id, generation_status="running"),
            ]
        )
        await db.flush()
        db.add(
            GenerationJobModel(
                id=uuid4().hex,
                kind="storyboard_line",
                user_id=owner,
                project_id=project["id"],
                project_task_id=task_id,
                storyboard_line_id=line_id,
                request={"_provider": provider, "_managedStoryboard": True},
                status="running",
                lease_expires_at=utcnow() - timedelta(seconds=1),
                attempt=MAX_INTERNAL_ATTEMPTS,
            )
        )
    assert await _recover_stale(("storyboard_line",), (provider,), MANAGED_STORYBOARD_QUEUE) == (0, 1)
    assert client.get(f"/api/tasks/{task_id}").json()["status"] == expected
    progress = client.get(f"/api/tasks/{task_id}/storyboard-batch-progress").json()
    assert progress["terminal"] and progress["total"] == 2
    assert progress["failed"] == (2 if other_shot == "failed" else 1)


def test_embedded_worker_starts_committed_custom_outline_and_prompt_after_restart(client, monkeypatch):
    import asyncio

    from app import worker

    # Simulate losing all wake notifications across the restart. Real Redis
    # blocking pops and cancellation are independently exercised by the middleware proof.
    async def missing_notifications(timeout, queues):
        await asyncio.sleep(0.05)

    monkeypatch.setattr(worker, "wait_for_worker_wakeup", missing_notifications)
    shot = {
        "index": 0,
        "shotType": "empty",
        "outlineScene": "山中",
        "outlineShot": "日出",
        "requiredCharacterIds": [],
        "intent": "建立",
        "characterAction": "无人",
        "emotionalFocus": "平静",
        "cameraPurpose": "广角",
    }
    outline = AsyncMock(return_value={"shots": [shot], "usageRecords": []})
    prompt = AsyncMock(return_value={"scenePrompt": "山中", "shotPrompt": "日出", "digitalHumanIds": [], "usage": {}})
    monkeypatch.setattr(general_execution, "generate_general_story_outline", outline)
    monkeypatch.setattr(line_execution, "generate_storyboard_line", prompt)
    project = client.post("/api/projects", json={"name": "冷启动分镜"}).json()
    response = client.post(
        f"/api/projects/{project['id']}/storyboards/general?compact=true",
        headers={"Idempotency-Key": uuid4().hex},
        json={
            "genre": "流行歌曲",
            "season": "秋",
            "gender": "女",
            "age_group": "青年",
            "visual_style": "写实",
            "empty_shot_count": 1,
            "character_shot_count": 0,
            "total_duration": 5,
        },
    )
    assert response.status_code == 201
    task_id = response.json()["taskId"]

    # The testclient's normal monitor is disabled. Start the real embedded Worker
    # only after the original request has returned and its notification is gone.
    async def restart():
        monitor = asyncio.create_task(run_custom_service())
        try:
            async with asyncio.timeout(20):
                while True:
                    async with session_factory() as db:
                        if (await db.get(ProjectTaskModel, task_id)).status == "ready":
                            break
                    if monitor.done():
                        await monitor
                    await asyncio.sleep(0.15)
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)

    # Redis connections used by the embedded Worker belong to the API's event loop.
    client.portal.call(restart)
    assert (outline.await_count, prompt.await_count) == (1, 1)
