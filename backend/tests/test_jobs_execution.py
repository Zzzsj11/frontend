from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest


def test_job_manager_keeps_excess_provider_calls_queued(monkeypatch) -> None:
    from app.jobs import Job, JobManager

    async def scenario() -> None:
        manager = JobManager({"video": asyncio.Semaphore(2)})
        persisted: list[tuple[str, str]] = []
        releases = [asyncio.Event() for _ in range(3)]
        started: list[str] = []

        async def fake_persist(job: Job) -> None:
            persisted.append((job.id, job.status))

        async def fake_persist_asset(_job: Job) -> None:
            return None

        monkeypatch.setattr(manager, "_persist", fake_persist)
        monkeypatch.setattr(manager, "_persist_asset", fake_persist_asset)

        jobs = [Job(id=f"queued-{index}", kind="video") for index in range(3)]

        def runner(index: int):
            async def run(job: Job) -> dict:
                started.append(job.id)
                await releases[index].wait()
                return {"videoUrl": f"/{job.id}.mp4"}

            return run

        tasks = [asyncio.create_task(manager._run(job, runner(index))) for index, job in enumerate(jobs)]
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        assert started == ["queued-0", "queued-1"]
        assert [job.status for job in jobs] == ["running", "running", "queued"]

        releases[0].set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert started == ["queued-0", "queued-1", "queued-2"]
        assert jobs[2].status == "running"

        releases[1].set()
        releases[2].set()
        await asyncio.gather(*tasks)
        assert all(job.status == "succeeded" for job in jobs)
        assert ("queued-2", "queued") not in persisted

    asyncio.run(scenario())


async def test_overdue_video_jobs_fail_after_twenty_minutes(client) -> None:
    from app.database import session_factory
    from app.jobs import jobs
    from app.models import GenerationJobModel, utcnow

    job_id = "job-overdue-video"
    async with session_factory() as db:
        db.add(
            GenerationJobModel(
                id=job_id,
                kind="video",
                status="running",
                phase="provider_running",
                request={"prompt": "timeout"},
                user_id="user-admin",
                created_at=utcnow() - timedelta(minutes=21),
            )
        )
        await db.commit()

    assert await jobs.expire_overdue_video_jobs() == 1
    async with session_factory() as db:
        row = await db.get(GenerationJobModel, job_id)
        assert row is not None
        assert row.status == "failed"
        assert row.phase == "failed"
        assert row.finished_at is not None
    assert row.error == "视频生成超过20分钟，已判定失败，请重新生成"


@pytest.mark.asyncio
async def test_all_in_one_old_running_video_without_timestamps_uses_legacy_deadline(client) -> None:
    from app.database import session_factory
    from app.jobs import jobs
    from app.models import GenerationJobModel, utcnow

    job_id = "job-all-in-one-long-queue"
    async with session_factory() as db:
        db.add(
            GenerationJobModel(
                id=job_id,
                kind="video",
                status="running",
                phase="provider_running",
                provider="all-in-one",
                request={"model": "doubao-seedance-2.0-all-in-one"},
                user_id="user-admin",
                created_at=utcnow() - timedelta(minutes=21),
            )
        )
        await db.commit()

    assert await jobs.expire_overdue_video_jobs() == 0
    async with session_factory() as db:
        row = await db.get(GenerationJobModel, job_id)
        assert row is not None and row.status == "running"
        row.created_at = utcnow() - timedelta(hours=2, minutes=1)
        await db.commit()

    assert await jobs.expire_overdue_video_jobs() == 1
    async with session_factory() as db:
        row = await db.get(GenerationJobModel, job_id)
        assert row is not None and row.status == "failed"
        assert "2小时" in row.error


async def test_waiting_for_video_slot_does_not_consume_execution_deadline(client):
    from app.database import session_factory
    from app.jobs import jobs
    from app.media_providers.polling import _remaining_video_job_timeout
    from app.models import GenerationJobModel, utcnow

    old = utcnow() - timedelta(days=2)
    recent = utcnow() - timedelta(minutes=3)
    async with session_factory.begin() as db:
        for key, status, submitted_at in [
            ("waiting", "queued", None),
            ("working", "running", recent),
            ("resume", "queued", recent),
            ("expired", "queued", old),
        ]:
            db.add(
                GenerationJobModel(
                    id="execution-clock-" + key,
                    user_id="user-admin",
                    kind="video",
                    status=status,
                    created_at=old,
                    provider="all-in-one",
                    provider_task_id="platform-" + key if submitted_at else None,
                    provider_submitted_at=submitted_at,
                    started_at=old if submitted_at else None,
                )
            )
    await jobs.expire_overdue_video_jobs()
    async with session_factory() as db:
        for key, expected in [("waiting", "queued"), ("working", "running"), ("resume", "queued"), ("expired", "failed")]:
            model = await db.get(GenerationJobModel, "execution-clock-" + key)
            assert model.status == expected
            remaining = _remaining_video_job_timeout(jobs._from_model(model))
            if key == "waiting":
                assert remaining == 7200
            elif key == "expired":
                assert remaining == 0
            else:
                assert 6950 < remaining < 7100


def test_job_manager_applies_independent_model_execution_pools(monkeypatch) -> None:
    from app.jobs import Job, JobManager

    async def scenario() -> None:
        manager = JobManager()
        releases = {name: asyncio.Event() for name in ("h3", "seedance")}
        started: list[str] = []

        async def fake_persist(_job: Job) -> None:
            return None

        async def fake_persist_asset(_job: Job) -> None:
            return None

        monkeypatch.setattr(manager, "_persist", fake_persist)
        monkeypatch.setattr(manager, "_persist_asset", fake_persist_asset)

        async def runner(job: Job) -> dict:
            pool = str((job.request or {})["_executionPool"])
            started.append(job.id)
            await releases[pool].wait()
            return {"videoUrl": f"/{job.id}.mp4"}

        jobs = [Job(id=f"h3-{index}", kind="video", request={"_executionPool": "h3", "_executionConcurrency": 2}) for index in range(3)] + [
            Job(id=f"seedance-{index}", kind="video", request={"_executionPool": "seedance", "_executionConcurrency": 4}) for index in range(3)
        ]
        tasks = [asyncio.create_task(manager._run(job, runner)) for job in jobs]
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        assert started[:2] == ["h3-0", "h3-1"]
        assert "h3-2" not in started
        assert {"seedance-0", "seedance-1", "seedance-2"}.issubset(started)

        releases["h3"].set()
        releases["seedance"].set()
        await asyncio.gather(*tasks)
        assert "h3-2" in started

    asyncio.run(scenario())


def test_model_execution_pool_is_shared_across_job_managers(monkeypatch) -> None:
    from app import jobs as jobs_module
    from app.jobs import Job, JobManager

    async def scenario() -> None:
        from unittest.mock import AsyncMock

        from app import redis_store

        offline = True
        broken = AsyncMock(side_effect=ConnectionError())
        monkeypatch.setattr(redis_store.redis, "eval", broken)
        held: set[str] = set()
        serial = 0

        async def acquire(_pool: str, limit: int, _ttl: int) -> str | None:
            nonlocal serial
            if offline:
                return await redis_store.acquire_execution_lease(_pool, limit, _ttl)
            if len(held) >= limit:
                return None
            serial += 1
            token = f"lease-{serial}"
            held.add(token)
            return token

        async def release(_pool: str, token: str) -> None:
            held.discard(token)

        async def renew(_pool: str, _token: str, _ttl: int) -> None:
            return None

        monkeypatch.setattr(jobs_module, "acquire_execution_lease", acquire)
        monkeypatch.setattr(jobs_module, "release_execution_lease", release)
        monkeypatch.setattr(jobs_module, "renew_execution_lease", renew)
        managers = [JobManager(), JobManager()]
        for manager in managers:
            monkeypatch.setattr(manager, "_persist", lambda _job: asyncio.sleep(0))
            monkeypatch.setattr(manager, "_persist_asset", lambda _job: asyncio.sleep(0))
        gate = asyncio.Event()
        started: list[str] = []

        async def runner(job: Job) -> dict:
            started.append(job.id)
            await gate.wait()
            return {}

        request = {"_executionPool": "shared", "_executionConcurrency": 1}
        tasks = [
            asyncio.create_task(managers[0]._run(Job(id="one", kind="video", request=request), runner)),
            asyncio.create_task(managers[1]._run(Job(id="two", kind="video", request=request), runner)),
        ]
        await asyncio.sleep(0.05)
        assert not started and broken.await_count >= 2
        offline = False
        for _ in range(60):
            if started:
                break
            await asyncio.sleep(0.05)
        assert len(started) == 1
        gate.set()
        await asyncio.gather(*tasks)
        assert sorted(started) == ["one", "two"]

    asyncio.run(scenario())


def test_uncertain_provider_submission_requires_manual_review(monkeypatch) -> None:
    from app import jobs as jobs_module
    from app.jobs import Job, JobManager

    async def scenario() -> None:
        manager = JobManager()

        async def fake_persist(_job: Job) -> None:
            return None

        monkeypatch.setattr(manager, "_persist", fake_persist)
        monkeypatch.setattr(jobs_module, "add_token_usage", lambda *_args, **_kwargs: None)

        async def uncertain(job: Job) -> dict:
            job.phase = "submitting_provider"
            raise TimeoutError("response lost")

        job = Job(id="uncertain-provider", kind="video")
        await manager._run(job, uncertain)
        assert job.status == "failed"
        assert job.phase == "manual_review"
        assert "不支持幂等重提" in (job.error or "")

    asyncio.run(scenario())


def test_uncertain_idempotent_provider_submission_reports_recovery_exhausted(monkeypatch) -> None:
    from app import jobs as jobs_module
    from app.jobs import Job, JobManager

    async def scenario() -> None:
        manager = JobManager()

        async def fake_persist(_job: Job) -> None:
            return None

        monkeypatch.setattr(manager, "_persist", fake_persist)
        monkeypatch.setattr(jobs_module, "add_token_usage", lambda *_args, **_kwargs: None)

        async def uncertain(job: Job) -> dict:
            job.phase = "submitting_provider"
            raise TimeoutError("response lost twice")

        job = Job(id="uncertain-idempotent", kind="video", idempotency_key="stable-key")
        await manager._run(job, uncertain)
        assert job.status == "failed"
        assert job.phase == "manual_review"
        assert "未返回可确认结果" in (job.error or "")
        assert "不支持幂等重提" not in (job.error or "")

    asyncio.run(scenario())


def test_definite_provider_rejection_is_not_marked_for_manual_review(monkeypatch) -> None:
    from app import jobs as jobs_module
    from app.jobs import Job, JobManager
    from app.media_providers.errors import ProviderRejectedError

    async def scenario() -> None:
        manager = JobManager()

        async def fake_persist(_job: Job) -> None:
            return None

        monkeypatch.setattr(manager, "_persist", fake_persist)
        monkeypatch.setattr(jobs_module, "add_token_usage", lambda *_args, **_kwargs: None)

        async def rejected(job: Job) -> dict:
            job.phase = "submitting_provider"
            raise ProviderRejectedError("额度已用尽")

        job = Job(id="rejected-provider", kind="image")
        await manager._run(job, rejected)
        assert job.status == "failed"
        assert job.phase == "failed"
        assert job.error == "额度已用尽"

    asyncio.run(scenario())


def test_external_worker_reconstructs_media_request(monkeypatch) -> None:
    from app import worker_runners as worker
    from app.jobs import Job

    captured = {}

    async def fake_generate(request, job):
        captured.update(request.model_dump())
        return {"job": job.id}

    monkeypatch.setattr(worker, "generate_image", fake_generate)
    job = Job(
        id="job-worker-image",
        kind="image",
        request={"prompt": "测试画面", "model": "image-model", "_provider": "yinghe", "_executionPool": "images"},
    )
    result = asyncio.run(worker._runner(job)(job))

    assert result == {"job": "job-worker-image"}
    assert captured["prompt"] == "测试画面"
    assert captured["model"] == "image-model"
    assert "_provider" not in captured


def test_external_worker_dispatches_chat_session(monkeypatch) -> None:
    from app import worker_runners as worker
    from app.jobs import Job

    async def fake_run(session_id, job):
        return {"sessionId": session_id, "jobId": job.id}

    monkeypatch.setattr(worker.chat_manager, "run_persisted", fake_run)
    job = Job(id="job-worker-chat", kind="chat", request={"session_id": "chat-123"})

    assert asyncio.run(worker._runner(job)(job)) == {"sessionId": "chat-123", "jobId": "job-worker-chat"}


def test_nested_provider_usage_is_normalized() -> None:
    from app.token_usage import normalize_usage

    normalized = normalize_usage({"taskId": "image-task", "rawUsage": {"input_tokens": 7, "output_tokens": 3072, "cached_tokens": 3, "images": 1}})

    assert normalized["inputTokens"] == 7
    assert normalized["outputTokens"] == 3072
    assert normalized["cachedInputTokens"] == 3
    assert normalized["totalTokens"] == 3079


def test_job_cache_is_best_effort_when_redis_is_unavailable(monkeypatch) -> None:
    from app import redis_store

    class BrokenRedis:
        async def set(self, *_args, **_kwargs):
            raise ConnectionError("redis unavailable")

        async def get(self, *_args, **_kwargs):
            raise ConnectionError("redis unavailable")

        async def publish(self, *_args, **_kwargs):
            raise ConnectionError("redis unavailable")

    monkeypatch.setattr(redis_store, "redis", BrokenRedis())

    async def scenario() -> None:
        await redis_store.cache_job("job-offline", {"status": "queued"})
        await redis_store.notify_worker("ass_outline")
        assert await redis_store.get_cached_job("job-offline") is None

    asyncio.run(scenario())


def test_worker_wakeup_wait_blocks_until_poll_timeout(monkeypatch) -> None:
    from app import redis_store

    class IdlePubSub:
        async def subscribe(self, *_channels):
            return None

        async def listen(self):
            yield {"type": "subscribe"}
            await asyncio.Event().wait()

        async def aclose(self):
            return None

    class IdleRedis:
        def pubsub(self):
            return IdlePubSub()

    monkeypatch.setattr(redis_store, "redis", IdleRedis())

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        await redis_store.wait_for_worker_wakeup(0.03)
        assert loop.time() - started >= 0.02

    asyncio.run(scenario())
