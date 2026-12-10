from __future__ import annotations

import pytest
from sqlalchemy import select

from app.database import session_factory
from app.models import (
    DigitalHumanModel,
    GenerationJobModel,
    ProjectCastModel,
    ProjectModel,
    ProjectTaskModel,
    StoryboardLineModel,
    UserModel,
)
from app.project_access import uid


async def _make_segment_retry_task(db, with_storyboard=True):
    """创建测试任务，返回 task_id。"""
    # 注意：必须用 username 锁定 admin。`limit(1)` 无 ORDER BY 时 SQLite 可能走主键覆盖索引，
    # 返回 id 字典序最小的用户——其它测试先跑创建用户后会让归属漂移，导致 client(admin) 404。
    user = (await db.execute(select(UserModel.id).where(UserModel.username == "admin"))).scalar_one()
    dhs = (await db.execute(select(DigitalHumanModel.id).where(DigitalHumanModel.deleted_at.is_(None)).limit(2))).scalars().all()
    project = ProjectModel(id=uid("proj"), user_id=user, name="test")
    db.add(project)
    await db.flush()
    sb = {}
    if with_storyboard:
        sb = {
            "storyBible": {
                "logline": "test",
                "characterPolicy": "",
                "shots": [
                    {
                        "index": 0,
                        "shotType": "character",
                        "requiredCharacterIds": [dhs[0]],
                        "locationId": "loc-0",
                        "intent": "t",
                        "characterAction": "",
                        "emotionalFocus": "",
                        "cameraPurpose": "",
                        "gapAfterAllocation": "none",
                    },
                    {
                        "index": 1,
                        "shotType": "empty",
                        "requiredCharacterIds": [],
                        "locationId": "loc-0",
                        "intent": "t",
                        "characterAction": "",
                        "emotionalFocus": "",
                        "cameraPurpose": "",
                        "gapAfterAllocation": "none",
                    },
                ],
                "scenePlan": [
                    {
                        "sceneIndex": 0,
                        "locationId": "loc-0",
                        "lineStart": 0,
                        "lineEnd": 1,
                        "locationName": "t",
                        "mood": "c",
                        "emotion": "s",
                        "visualTone": "d",
                        "narrativePurpose": "i",
                    }
                ],
                "failedSegments": [{"sceneIndex": 0, "locationName": "t", "error": "model error"}],
                "locations": [{"id": "loc-0", "name": "t", "purpose": "i"}],
                "motifs": [],
                "globalVisual": {},
            },
        }
    task = ProjectTaskModel(
        id=uid("task"),
        project_id=project.id,
        title="test",
        storyboard_type="ass" if with_storyboard else "general",
        status="generating",
        storyboard_config=sb,
    )
    db.add(task)
    await db.flush()
    if with_storyboard:
        for i in range(2):
            db.add(
                StoryboardLineModel(
                    id=uid("line"),
                    project_task_id=task.id,
                    sort_order=i,
                    lyrics=f"line {i}",
                    start_time=float(i * 5),
                    end_time=float((i + 1) * 5),
                    shot_options={"outlineStatus": "failed" if i == 0 else "done", "segmentType": "lyric", "timelineLabel": f"line {i}"},
                    planned_duration=5,
                )
            )
        db.add(ProjectCastModel(id=uid("cast"), project_task_id=task.id, digital_human_id=dhs[0], sort_order=0))
    await db.commit()
    return task.id


@pytest.mark.asyncio
async def test_segment_retry_202_and_409(client):
    """POST segment regenerate 返回 202，重复提交返回 409。"""
    async with session_factory() as db:
        task_id = await _make_segment_retry_task(db)

    r = client.post(f"/api/tasks/{task_id}/storyboard-outline/segments/0/regenerate")
    assert r.status_code == 202
    assert r.json()["status"] == "segment_retrying"
    assert r.json()["jobId"]
    async with session_factory() as db:
        job = await db.get(GenerationJobModel, r.json()["jobId"])
        assert job is not None
        assert job.kind == "ass_segment_retry"
        assert job.project_task_id == task_id
        assert job.user_id is not None
        assert job.request["scene_index"] == 0
        assert job.request["segments"]
        assert job.request["scene_plan"]
        assert job.request["story_bible"]
        assert job.request["selected_humans"]

    r2 = client.post(f"/api/tasks/{task_id}/storyboard-outline/segments/0/regenerate")
    assert r2.status_code == 409
    assert "正在重新生成" in r2.json()["detail"]

    r3 = client.post(f"/api/tasks/{task_id}/storyboard-outline/segments/99/regenerate")
    assert r3.status_code == 422

    async with session_factory() as db:
        gid = await _make_segment_retry_task(db, with_storyboard=False)
    r4 = client.post(f"/api/tasks/{gid}/storyboard-outline/segments/0/regenerate")
    assert r4.status_code == 422
    assert "ASS" in r4.json()["detail"]


@pytest.mark.asyncio
async def test_segment_retry_progress_in_task(client):
    """段重试进度可通过 GET /tasks/{id} 查询 outlineProgress。"""
    async with session_factory() as db:
        task_id = await _make_segment_retry_task(db)

    client.post(f"/api/tasks/{task_id}/storyboard-outline/segments/0/regenerate")

    r = client.get(f"/api/tasks/{task_id}")
    assert r.status_code == 200
    progress = (r.json().get("storyboardConfig") or {}).get("outlineProgress") or {}
    assert progress.get("phase") == "segment_retry"
    assert progress.get("sceneIndex") == 0


@pytest.mark.asyncio
async def test_segment_retry_failure_marks_progress(client, monkeypatch):
    """段重试后台任务失败：outlineProgress 落为 segment_retry_failed 并带回错误信息。"""
    import time

    from app.storyboards import segment_execution

    async with session_factory() as db:
        task_id = await _make_segment_retry_task(db)

    async def boom(**kwargs):
        raise RuntimeError("LLM 抖动")

    monkeypatch.setattr(segment_execution, "regenerate_ass_scene_segment", boom)
    response = client.post(f"/api/tasks/{task_id}/storyboard-outline/segments/0/regenerate")
    assert response.status_code == 202

    deadline = time.monotonic() + 3
    progress = {}
    while time.monotonic() < deadline:
        task = client.get(f"/api/tasks/{task_id}").json()
        progress = (task.get("storyboardConfig") or {}).get("outlineProgress") or {}
        if progress.get("phase") == "segment_retry_failed":
            break
        time.sleep(0.01)
    assert progress.get("phase") == "segment_retry_failed"
    assert progress.get("sceneIndex") == 0
    assert "LLM 抖动" in progress.get("error", "")
