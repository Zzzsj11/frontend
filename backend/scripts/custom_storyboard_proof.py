"""Exercise durable custom admission against the isolated Postgres acceptance fixture."""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import func, select

from app import custom_storyboard
from app.config import settings
from app.database import session_factory
from app.jobs import jobs
from app.models import DailyUsageQuotaModel, GenerationJobModel, ProjectTaskModel, StoryboardLineModel, TokenUsageModel
from app.storyboards import execution as storyboard_execution
from app.storyboards import general_execution, line_execution
from app.usage_quota import quota_date


async def verify_custom_batch(client, project_id, user_id, headers):
    assert settings.job_execution_mode == "worker"
    quota = select(DailyUsageQuotaModel.usage_count).where(
        DailyUsageQuotaModel.user_id == user_id, DailyUsageQuotaModel.category == "chat", DailyUsageQuotaModel.usage_date == quota_date()
    )
    async with session_factory() as db:
        before = await db.scalar(quota) or 0

    url = f"/api/projects/{project_id}/storyboards/general?compact=true"
    payload = {
        "genre": "流行歌曲",
        "season": "秋",
        "gender": "女",
        "age_group": "青年",
        "visual_style": "电影写实",
        "empty_shot_count": 100,
        "character_shot_count": 0,
        "group_count": 100,
        "total_duration": 1000,
    }
    headers = {**headers, "Idempotency-Key": str(uuid4())}
    created = await client.post(url, json=payload, headers=headers)
    assert created.status_code == 201, created.text[:400]
    body = created.json()
    task_ids = {task["taskId"] for task in body["tasks"]}
    assert body["serverManaged"] and len(task_ids) == len(body["lines"]) == 100
    assert all(not item["lines"] for item in body["tasks"])
    replay = await client.post(url, json=payload, headers=headers)
    assert replay.status_code == 201 and replay.json()["taskId"] == body["taskId"]
    row = GenerationJobModel
    query = select(row).where(row.project_id == project_id, row.user_id == user_id, row.project_task_id.in_(task_ids)).order_by(row.created_at, row.id)
    async with session_factory() as db:
        groups = list(await db.scalars(query.where(row.kind == "general_outline")))
        assert len(groups) == 100
        assert (await db.scalar(select(func.count()).select_from(StoryboardLineModel).where(StoryboardLineModel.project_task_id.in_(task_ids)))) == 10_000
        assert await db.scalar(quota) == before + 10_100
        assert all(item.request["initialLinesPending"] and len(item.request["initialLineIds"]) == 100 for item in groups)

    shot = {
        "shotType": "empty",
        "outlineScene": "山中",
        "outlineShot": "日出",
        "requiredCharacterIds": [],
        "intent": "建立",
        "characterAction": "无人",
        "emotionalFocus": "平静",
        "cameraPurpose": "广角",
    }
    mock_outline = {"shots": [dict(shot, index=i) for i in range(100)], "usageRecords": []}
    mock_line = {"scenePrompt": "山中", "shotPrompt": "日出", "digitalHumanIds": [], "usage": {}}
    with (
        patch.object(general_execution, "generate_general_story_outline", new=AsyncMock(return_value=mock_outline)) as outlines,
        patch.object(line_execution, "generate_storyboard_line", new=AsyncMock(return_value=mock_line)) as prompts,
    ):
        for group in groups[:2]:
            await jobs.run_claimed(jobs._from_model(group), storyboard_execution.run_storyboard_job)
        assert await custom_storyboard.admit_custom_lines(user_id) == 100
        assert await custom_storyboard.admit_custom_lines(user_id) == 0
        async with session_factory() as db:
            item = await db.scalar(query.where(row.kind == "storyboard_line", row.status == "queued").limit(1))
            assert item.agent_name == "code-agent" and item.agent_run_id and item.test_run_id
            assert item.generation_origin == "agent_test"
        await jobs.run_claimed(jobs._from_model(item), storyboard_execution.run_storyboard_job)
        assert await custom_storyboard.admit_custom_lines(user_id) == 1
        assert await custom_storyboard.admit_custom_lines(user_id) == 0
        assert (outlines.await_count, prompts.await_count) == (2, 1)
    async with session_factory() as db:
        assert await db.scalar(quota) == before + 10_100
        assert await db.scalar(select(func.count()).select_from(ProjectTaskModel).where(ProjectTaskModel.id.in_(task_ids))) == 100
        assert len(list(await db.scalars(query.where(row.kind == "storyboard_line", row.status == "queued")))) == 100
        assert await db.scalar(select(TokenUsageModel.id).where(TokenUsageModel.generation_job_id == item.id, TokenUsageModel.generation_origin == "agent_test")) is not None
    return {"groups": 100, "lines": 10000, "reserved_text_requests": 10100, "prompt_window": 100, "mock_outlines": 2, "mock_prompt_completions": 1}
