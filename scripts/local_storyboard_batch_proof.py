"""Exercise actual 10,000-job admission against disposable PostgreSQL and Redis."""

from __future__ import annotations

import asyncio
import os
import time
from uuid import uuid4

from local_middleware_proof import restrict_network


async def prove():
    # This check precedes importing the API. No external sockets or paid model keys.
    restrict_network()
    os.environ.update(
        APP_ENV="development",
        RUNTIME_SECRETS_FILE="/nonexistent/mv-batch-proof",
        JOB_EXECUTION_MODE="worker",
        ALL_IN_ONE_API_KEY="synthetic-local-batch",
    )
    import httpx
    from app.auth import hash_password
    from app.database import close_database, session_factory
    from app.main import app
    from app.models import (
        DailyUsageQuotaModel,
        GenerationJobModel,
        ProjectTaskModel,
        UserModel,
    )
    from app.redis_store import close_redis
    from sqlalchemy import func, select

    tag = "batch-proof-" + uuid4().hex
    user_ids = [tag + "-a", tag + "-b"]
    password = uuid4().hex
    attribution = {
        "X-Agent-Name": "code-agent",
        "X-Agent-Run-Id": tag,
        "X-Test-Run-Id": tag,
    }
    try:
        async with session_factory.begin() as db:
            for user_id in user_ids:
                db.add(
                    UserModel(
                        id=user_id,
                        username=user_id,
                        password_hash=hash_password(password),
                        must_change_password=False,
                        daily_video_limit=30000,
                        daily_chat_limit=30000,
                    )
                )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://local"
        ) as client:
            owners, projects = [], []
            for user_id in user_ids:
                login = await client.post(
                    "/api/auth/login",
                    json={"username": user_id, "password": password},
                    headers=attribution,
                )
                login.raise_for_status()
                headers = {
                    **attribution,
                    "Authorization": "Bearer " + login.json()["accessToken"],
                }
                owners.append(headers)
                project = await client.post(
                    "/api/projects", json={"name": tag}, headers=headers
                )
                project.raise_for_status()
                projects.append(project.json()["id"])

            full = {
                "genre": "流行",
                "empty_shot_count": 40,
                "character_shot_count": 60,
                "group_count": 100,
                "total_duration": 1000,
            }
            single = {
                **full,
                "empty_shot_count": 1,
                "character_shot_count": 0,
                "group_count": 1,
                "total_duration": 10,
            }

            async def submit(owner, project, body, key):
                return await client.post(
                    f"/api/projects/{project}/storyboards/general/random?compact=true",
                    json=body,
                    headers={**owner, "Idempotency-Key": key},
                )

            started = time.monotonic()
            first, retry, other = await asyncio.gather(
                submit(owners[0], projects[0], full, tag),
                submit(owners[0], projects[0], full, tag),
                submit(owners[1], projects[1], single, tag),
            )
            for response in (first, retry, other):
                assert response.status_code == 201, (
                    response.status_code,
                    response.text[:300],
                )
            assert first.json() == retry.json()

            async def check_progress(task_id, headers, expected_done):
                progress_url = f"/api/tasks/{task_id}/storyboard-batch-progress"
                begin = time.monotonic()
                progress = await client.get(progress_url, headers=headers)
                elapsed = time.monotonic() - begin
                progress.raise_for_status()
                body = progress.json()
                assert (
                    body["total"] == 10000
                    and body["succeeded"] == expected_done
                    and body["groupCount"] == 100
                )
                assert (
                    body["queued"]
                    + body["running"]
                    + body["succeeded"]
                    + body["failed"]
                    == body["total"]
                )
                # A regression previously scanned 50M candidate pairs and took 40 seconds.
                assert elapsed < 5, f"10k batch progress took {elapsed:.2f}s"
                print(
                    f"{body['kind']} progress: {elapsed:.3f}s, {len(progress.content)} bytes",
                    flush=True,
                )
                return progress_url

            progress_url = await check_progress(
                first.json()["tasks"][42]["taskId"], owners[0], 0
            )
            assert (
                await client.get(progress_url, headers=owners[1])
            ).status_code == 404
            assert len(first.json()["tasks"]) == len(first.json()["lines"]) == 100
            assert len(first.content) < 512_000, len(first.content)
            assert (
                await submit(owners[0], projects[0], single, tag)
            ).status_code == 409
            assert (
                await submit(owners[0], projects[0], single, tag + "-overflow")
            ).status_code == 429
            assert (
                await submit(owners[1], projects[0], single, tag)
            ).status_code == 404
            async with session_factory() as db:
                for uid, project_id, number, groups in zip(
                    user_ids, projects, [10000, 1], [100, 1], strict=True
                ):
                    counts = await db.execute(
                        select(
                            func.count(GenerationJobModel.id),
                            func.count(
                                func.distinct(GenerationJobModel.storyboard_line_id)
                            ),
                            func.count(
                                func.distinct(GenerationJobModel.project_task_id)
                            ),
                        ).where(
                            GenerationJobModel.user_id == uid,
                            GenerationJobModel.project_id == project_id,
                            GenerationJobModel.kind == "video",
                            GenerationJobModel.status == "queued",
                            GenerationJobModel.provider_task_id.is_(None),
                            GenerationJobModel.agent_run_id == tag,
                            GenerationJobModel.test_run_id == tag,
                            GenerationJobModel.generation_origin == "agent_test",
                            GenerationJobModel.agent_name == "code-agent",
                        )
                    )
                    assert counts.one() == (number, number, groups)
                    assert (
                        await db.scalar(
                            select(func.count())
                            .select_from(ProjectTaskModel)
                            .where(ProjectTaskModel.project_id == project_id)
                        )
                        == groups
                    )
                    assert (
                        await db.scalar(
                            select(DailyUsageQuotaModel.usage_count).where(
                                DailyUsageQuotaModel.user_id == uid,
                                DailyUsageQuotaModel.category == "video",
                            )
                        )
                        == number
                    )
            print(
                f"Random storyboard proof passed: 10000 queued, same-key concurrent replay, isolated users, quota rollback, {len(first.content)} response bytes, {time.monotonic() - started:.2f}s",
                flush=True,
            )

            from scripts.custom_storyboard_proof import verify_custom_batch

            custom_project = await client.post(
                "/api/projects", json={"name": tag + "-custom"}, headers=owners[1]
            )
            custom_project.raise_for_status()
            report = await verify_custom_batch(
                client, custom_project.json()["id"], user_ids[1], owners[1]
            )
            async with session_factory() as db:
                task_id = await db.scalar(
                    select(ProjectTaskModel.id)
                    .where(ProjectTaskModel.project_id == custom_project.json()["id"])
                    .limit(1)
                )
            await check_progress(task_id, owners[1], 1)
            print("Custom storyboard proof passed", report, flush=True)
    finally:
        await close_redis()
        await close_database()


if __name__ == "__main__":
    asyncio.run(prove())
