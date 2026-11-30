from unittest.mock import AsyncMock
from uuid import uuid4

from sqlalchemy import func, select

from app import custom_storyboard, domain
from app.database import session_factory
from app.jobs import jobs
from app.models import DailyUsageQuotaModel, GenerationJobModel, ProjectTaskModel
from app.story_bible import exact_durations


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

    monkeypatch.setattr(domain, "generate_general_story_outline", generate_outline)
    monkeypatch.setattr(domain, "generate_storyboard_line", AsyncMock(return_value={"scenePrompt": "海岸", "shotPrompt": "广角", "digitalHumanIds": [], "usage": {}}))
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
        await jobs.run_claimed(jobs._from_model(row), domain.run_storyboard_job)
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
            await jobs.run_claimed(jobs._from_model(row), domain.run_storyboard_job)
        assert await custom_storyboard.admit_custom_lines(owner) == (2 if iteration == 0 else 0)
    async with session_factory() as db:
        assert await db.scalar(quota) == before + 6
        assert set(await db.scalars(select(ProjectTaskModel.status).where(ProjectTaskModel.project_id == project["id"]))) == {"ready"}
        assert len(list(await db.scalars(by_kind))) == 6


def test_hundred_shot_duration_plan_respects_steps_and_ties():
    assert exact_durations(1470, 100, {"durations": {"min": 2, "max": 30}}) == [15] * 70 + [14] * 30
    assert exact_durations(605, 100, {"durationOptions": [4, 6, 8]}) == [8] * 2 + [6] * 98
