from __future__ import annotations

import json
import sqlite3

import pytest
from conftest import TEST_DB
from job_fixtures import _insert_owned_job


def test_generation_concurrency_limit_returns_429(client, monkeypatch, isolated_jobs_db) -> None:
    from app.api import images as images_api
    from app.api import videos as videos_api

    user = client.get("/api/auth/me").json()

    async def fake_image(payload, job) -> dict:
        return {"urls": ["https://tos.test/images/ok.png"]}

    async def fake_video(payload, job) -> dict:
        return {"videoUrl": "https://tos.test/videos/ok.mp4", "coverUrl": "https://tos.test/images/ok.png", "duration": 5}

    async def enough_balance(items) -> dict:
        return {"estimatedCost": 10.0, "availableBalance": 100.0}

    monkeypatch.setattr(images_api, "generate_image", fake_image)
    monkeypatch.setattr(videos_api, "generate_video", fake_video)
    monkeypatch.setattr(videos_api, "ensure_video_batch_balance", enough_balance)

    # 上限 200：占满活跃图片任务后，第 201 个被拒（429 在消耗配额之前）
    for index in range(200):
        _insert_owned_job(f"job-conc-img-{index}", db_path=isolated_jobs_db, user_id=user["id"], kind="image")
    blocked = client.post("/api/generations/images", json={"prompt": "concurrency"})
    assert blocked.status_code == 429
    assert "图片" in blocked.json()["detail"] and "200" in blocked.json()["detail"]

    # 终态与软删除不占额度：一条转 failed、一条软删后可再各进一条
    connection = sqlite3.connect(isolated_jobs_db, timeout=10)
    try:
        connection.execute("UPDATE generation_jobs SET status = 'failed' WHERE id = 'job-conc-img-0'")
        connection.execute("UPDATE generation_jobs SET deleted_at = datetime('now') WHERE id = 'job-conc-img-1'")
        connection.commit()
    finally:
        connection.close()
    assert client.post("/api/generations/images", json={"prompt": "after-terminal"}).status_code == 202
    assert client.post("/api/generations/images", json={"prompt": "after-soft-delete"}).status_code == 202

    # 类型独立：图片占满不影响视频提交
    assert client.post("/api/generations/videos", json={"prompt": "v", "duration": 5}).status_code == 202
    batch = client.post(
        "/api/generations/videos/batch",
        json={"items": [{"prompt": "batch-a", "duration": 5}, {"prompt": "batch-b", "duration": 5}]},
    )
    assert batch.status_code == 202
    assert batch.json()["count"] == 2
    assert len(batch.json()["jobs"]) == 2

    # 用户隔离：其它用户占满图片额度不影响当前用户
    for index in range(200):
        _insert_owned_job(f"job-conc-other-{index}", db_path=isolated_jobs_db, user_id="user-not-admin", kind="image")
    assert client.post("/api/generations/images", json={"prompt": "isolation"}).status_code == 202


def test_generation_status_batch_is_owned_and_returns_many_jobs(client) -> None:
    user = client.get("/api/auth/me").json()
    _insert_owned_job("job-batch-one", user_id=user["id"], status="running")
    _insert_owned_job("job-batch-two", user_id=user["id"], kind="video", status="succeeded")
    _insert_owned_job("job-batch-other", user_id="user-not-admin", status="running")

    response = client.post(
        "/api/generations/status",
        json={"ids": ["job-batch-one", "job-batch-two", "job-batch-other"]},
    )
    assert response.status_code == 200
    assert {item["id"] for item in response.json()} == {"job-batch-one", "job-batch-two"}
    observed = client.post("/api/generations/observed", json={"ids": ["job-batch-one", "job-batch-two", "job-batch-other"]})
    assert observed.status_code == 200
    assert observed.json()["observed"] == 1
    connection = sqlite3.connect(TEST_DB)
    try:
        own = connection.execute("SELECT first_result_observed_at FROM generation_jobs WHERE id = 'job-batch-two'").fetchone()[0]
        other = connection.execute("SELECT first_result_observed_at FROM generation_jobs WHERE id = 'job-batch-other'").fetchone()[0]
    finally:
        connection.close()
    assert own is not None
    assert other is None


@pytest.mark.parametrize("model", ["doubao-seedance-2.0-all-in-one", "minimax-h3-all-in-one"])
def test_video_submission_preserves_the_prompt_for_each_line_type(client, monkeypatch, model, isolated_jobs_db):
    import time

    from app import video_metadata
    from app.api import images as images_api
    from app.api import videos as videos_api

    captured = []

    async def fake_video(payload, job):
        captured.append(payload.prompt)
        return {"videoUrl": "https://tos.test/quality.mp4", "coverUrl": "https://tos.test/quality.png", "duration": 5}

    async def fake_quota(*args, **kwargs):
        return 1

    async def fake_metadata(url):
        return {}

    monkeypatch.setattr(images_api, "consume_daily_quota", fake_quota)
    monkeypatch.setattr(video_metadata, "probe_video_url", fake_metadata)
    monkeypatch.setattr(videos_api, "generate_video", fake_video)
    project = client.post("/api/projects", json={"name": "Shot quality"}).json()
    response = client.post(
        f"/api/projects/{project['id']}/storyboards/general/random",
        json={"genre": "流行歌曲", "empty_shot_count": 1, "character_shot_count": 1, "total_duration": 10, "video_model": "doubao-seedance-2.0-all-in-one"},
    )
    assert response.status_code == 201, response.text
    task = response.json()
    for line in task["lines"]:
        for prompt in ("用户手动编辑的镜头", line["shotPrompt"]):
            response = client.post(
                "/api/generations/videos",
                json={"model": model, "prompt": prompt, "project_task_id": task["taskId"], "storyboard_line_id": line["id"], "duration": 5},
            )
            assert response.status_code == 202, response.text
            for _ in range(100):
                state = client.get(f"/api/generations/{response.json()['id']}").json()
                if state["status"] in {"succeeded", "failed"}:
                    break
                time.sleep(0.01)
            assert state["status"] == "succeeded", state
            with sqlite3.connect(isolated_jobs_db) as conn:
                request = json.loads(conn.execute("SELECT request FROM generation_jobs WHERE id=?", (response.json()["id"],)).fetchone()[0])
            assert request["prompt"] == prompt
            assert "_compiledPrompt" not in request
    assert captured == [prompt for line in task["lines"] for prompt in ("用户手动编辑的镜头", line["shotPrompt"])]
