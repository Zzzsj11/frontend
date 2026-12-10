"""P2 切换路径瘦身：GET /tasks/{id} 的 N+1 消除与 history=0 响应裁剪、单行全量端点。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update

from app.database import session_factory
from app.models import (
    ProjectModel,
    ProjectTaskModel,
    SceneAssetModel,
    ShotAssetModel,
    StoryboardLineModel,
    UserModel,
    utcnow,
)
from app.project_access import uid
from app.storyboards import outline_routes


async def _make_task_with_assets(db) -> tuple[str, str, str]:
    """创建任务 + 一条分镜 + 场景图 2 版 / 视频 3 版（最新为 current），返回 (task_id, line_id, 另一个任务的 task_id)。"""
    # 用 username 锁定 admin，避免其他测试先跑创建用户后归属漂移（见 test_outline_segment_retry.py 注释）
    user = (await db.execute(select(UserModel.id).where(UserModel.username == "admin"))).scalar_one()
    project = ProjectModel(id=uid("proj"), user_id=user, name="trim")
    db.add(project)
    await db.flush()
    task = ProjectTaskModel(id=uid("task"), project_id=project.id, title="trim", storyboard_type="ass", status="ready")
    other = ProjectTaskModel(id=uid("task"), project_id=project.id, title="other", storyboard_type="ass", status="ready")
    db.add_all([task, other])
    await db.flush()
    line = StoryboardLineModel(
        id=uid("line"),
        project_task_id=task.id,
        sort_order=0,
        lyrics="line 0",
        start_time=0.0,
        end_time=5.0,
        planned_duration=5,
        generation_status="succeeded",
    )
    db.add(line)
    await db.flush()
    for index in range(2):
        db.add(
            SceneAssetModel(
                id=uid("scene"),
                storyboard_line_id=line.id,
                image_url=f"https://example.com/scene-{index}.png",
                is_current=index == 1,
            )
        )
    for index in range(3):
        db.add(
            ShotAssetModel(
                id=uid("shot"),
                storyboard_line_id=line.id,
                cover_url=f"https://example.com/cover-{index}.png",
                video_url=f"https://example.com/video-{index}.mp4",
                duration=5.0,
                is_current=index == 2,
            )
        )
    await db.commit()
    return task.id, line.id, other.id


@pytest.mark.asyncio
async def test_get_task_default_returns_full_asset_history(client):
    """默认（不带 history 参数）保持全量资产历史，兼容现有调用方。"""
    async with session_factory() as db:
        task_id, _, _ = await _make_task_with_assets(db)

    r = client.get(f"/api/tasks/{task_id}")
    assert r.status_code == 200
    line = r.json()["lines"][0]
    assert len(line["sceneAssets"]) == 2
    assert len(line["shotAssets"]) == 3
    assert "shotAssetCount" not in line
    assert [a["isCurrent"] for a in line["shotAssets"]] == [False, False, True]
    assert all("generationJobId" in asset for asset in line["shotAssets"])
    assert all("generationElapsedSeconds" in asset for asset in line["shotAssets"])


@pytest.mark.asyncio
async def test_get_task_history_trimmed(client):
    """history=0：每行只回传当前选用资产，并附历史版本计数。"""
    async with session_factory() as db:
        task_id, _, _ = await _make_task_with_assets(db)

    r = client.get(f"/api/tasks/{task_id}?history=0")
    assert r.status_code == 200
    line = r.json()["lines"][0]
    assert line["sceneAssetCount"] == 2
    assert line["shotAssetCount"] == 3
    assert line["voiceAssetCount"] == 0
    assert len(line["sceneAssets"]) == 1
    assert len(line["shotAssets"]) == 1
    assert line["shotAssets"][0]["isCurrent"] is True
    assert line["shotAssets"][0]["videoUrl"] == "https://example.com/video-2.mp4"


@pytest.mark.asyncio
async def test_get_storyboard_line_returns_full_history(client):
    """单行端点返回完整资产历史（详情弹窗懒加载 / 生成落定增量合并）。"""
    async with session_factory() as db:
        task_id, line_id, _ = await _make_task_with_assets(db)

    r = client.get(f"/api/tasks/{task_id}/storyboard-lines/{line_id}")
    assert r.status_code == 200
    line = r.json()
    assert line["id"] == line_id
    assert len(line["shotAssets"]) == 3
    assert len(line["sceneAssets"]) == 2
    assert "shotAssetCount" not in line


@pytest.mark.asyncio
async def test_get_storyboard_line_task_mismatch(client):
    """单行端点：分镜不属于指定子项目时 422；不存在的行 404。"""
    async with session_factory() as db:
        task_id, line_id, other_task_id = await _make_task_with_assets(db)

    r = client.get(f"/api/tasks/{other_task_id}/storyboard-lines/{line_id}")
    assert r.status_code == 422
    assert client.get(f"/api/tasks/{task_id}/storyboard-lines/line-missing").status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False])
async def test_compact_and_history_agree_on_available_video_count(client, available):
    async with session_factory() as db:
        task_id, line_id, _ = await _make_task_with_assets(db)
        shots = list(await db.scalars(select(ShotAssetModel).where(ShotAssetModel.storyboard_line_id == line_id).order_by(ShotAssetModel.created_at)))
        await db.execute(update(ShotAssetModel).where(ShotAssetModel.id == shots[2].id).values(deleted_at=utcnow()))
        if not available:
            await db.execute(update(ShotAssetModel).where(ShotAssetModel.id.in_([s.id for s in shots[:2]])).values(video_url=""))
            shots[0].is_current = True
        await db.commit()

    compact = client.get(f"/api/tasks/{task_id}?history=0").json()["lines"][0]
    full = client.get(f"/api/tasks/{task_id}/storyboard-lines/{line_id}").json()
    assert compact["shotVersionCount"] == len(full["shotAssets"]) == 2
    assert compact["availableVideoCount"] == full["availableVideoCount"] == (2 if available else 0)
    assert compact["shotAssetCount"] == compact["availableVideoCount"]
    assert len(compact["shotAssets"]) == (0 if available else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["finished", "revoked", "deleted"])
async def test_outline_events_keep_scope_and_terminate_after_progress_update(client, monkeypatch, stop):
    async with session_factory() as db:
        task_id, _, _ = await _make_task_with_assets(db)
        task = await db.get(ProjectTaskModel, task_id)
        owner = (await db.get(ProjectModel, task.project_id)).user_id
        task.status = "outlining"
        task.storyboard_config = {"largePrivateOutline": "x" * 16384, "outlineProgress": {"phase": "planning"}}
        await db.commit()

        session_active = AsyncMock(side_effect=[True, stop != "revoked"])
        monkeypatch.setattr(outline_routes, "stream_session_active", session_active)
        request = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))
        response = await outline_routes.storyboard_outline_events(task_id, request, SimpleNamespace(id=owner), db)
        first = json.loads((await anext(response.body_iterator)).removeprefix("data: "))
        assert first == {"type": "outline", "taskId": task_id, "status": "outlining", "progress": {"phase": "planning"}}
        async with session_factory.begin() as writer:
            if stop == "deleted":
                await writer.execute(update(ProjectModel).where(ProjectModel.id == task.project_id).values(deleted_at=utcnow()))
            else:
                await writer.execute(
                    update(ProjectTaskModel).where(ProjectTaskModel.id == task_id).values(status="ready", storyboard_config={"outlineProgress": {"phase": "complete"}})
                )
        events = [json.loads(text.removeprefix("data: ")) async for text in response.body_iterator]
        assert events == ([{"type": "outline", "taskId": task_id, "status": "ready", "progress": {"phase": "complete"}}] if stop == "finished" else [])
        assert session_active.await_count == 2
