from __future__ import annotations

import asyncio
import time

import pytest
from job_fixtures import _insert_job, _job_row

from app.media_providers import polling as media_polling


async def test_set_provider_task_persists_immediately(client) -> None:
    from app.jobs import jobs as job_manager

    _insert_job("job-provider-task")
    job = await job_manager.get("job-provider-task")
    assert job is not None
    await job_manager.set_provider_task(job, "yinghe", "pt-123", idempotency_key="idem-1")
    row = _job_row("job-provider-task")
    assert row["provider"] == "yinghe"
    assert row["provider_task_id"] == "pt-123"
    assert row["idempotency_key"] == "idem-1"
    cached = await job_manager.get("job-provider-task")
    assert cached is not None and cached.provider_task_id == "pt-123"


class _FakeResponse:
    def __init__(self, payload: dict | None = None, *, boom: bool = False) -> None:
        self._payload = payload or {}
        self._boom = boom

    def raise_for_status(self) -> None:
        if self._boom:
            import httpx

            raise httpx.ConnectError("connection reset")

    def json(self) -> dict:
        return self._payload


class _FakeClient:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)

    async def get(self, _url: str, headers=None) -> _FakeResponse:
        return self._responses.pop(0)


async def test_poll_tolerates_transient_errors_until_limit() -> None:
    from app.jobs import Job
    from app.media_providers.errors import ProviderError
    from app.media_providers.polling import POLL_MAX_CONSECUTIVE_ERRORS, _poll

    flaky = _FakeClient(
        [
            _FakeResponse(boom=True),
            _FakeResponse(boom=True),
            _FakeResponse({"code": 200, "data": {"status": "SUCCESS", "progress": 100}}),
        ]
    )
    data = await _poll(flaky, "http://provider", {}, Job(id="job-poll-ok", kind="image"), timeout_seconds=60, interval_seconds=0)
    assert data["status"] == "SUCCESS"

    failing = _FakeClient([_FakeResponse(boom=True) for _ in range(POLL_MAX_CONSECUTIVE_ERRORS + 1)])
    with pytest.raises(ProviderError, match="连续失败"):
        await _poll(failing, "http://provider", {}, Job(id="job-poll-bad", kind="image"), timeout_seconds=60, interval_seconds=0)


def test_provider_poll_scheduler_spreads_200_tasks_over_30_ticks() -> None:
    from app.jobs import Job
    from app.media_providers.polling import ProviderPollScheduler, _poll_batch_size, _ScheduledPoll

    async def scenario() -> None:
        scheduler = ProviderPollScheduler(coverage_seconds=30)
        loop = asyncio.get_running_loop()
        for index in range(200):
            job = Job(id=f"provider-{index}", kind="video")
            scheduler._entries[job.id] = _ScheduledPoll(job, "https://provider.test", {}, float("inf"), loop.create_future())
            scheduler._queue.append(job.id)

        assert _poll_batch_size(200, 30) == 7
        batches = [scheduler._take_batch() for _ in range(30)]
        assert [len(batch) for batch in batches[:28]] == [7] * 28
        assert len(batches[28]) == 200 - 7 * 28
        assert len(batches[29]) == 0
        assert len({entry.job.id for batch in batches for entry in batch}) == 200

    asyncio.run(scenario())


def test_gpt_image_timeout_is_ten_minutes_and_survives_worker_restart(monkeypatch) -> None:
    from app.jobs import Job

    assert media_polling.IMAGE_POLL_TIMEOUT_SECONDS == 600
    monkeypatch.setattr(time, "time", lambda: 1_000.0)
    fresh = Job(id="image-fresh", kind="image", provider_submitted_at=700.0)
    expired = Job(id="image-expired", kind="image", provider_submitted_at=399.0)

    assert media_polling._remaining_provider_timeout(fresh, media_polling.IMAGE_POLL_TIMEOUT_SECONDS) == 300.0
    assert media_polling._remaining_provider_timeout(expired, media_polling.IMAGE_POLL_TIMEOUT_SECONDS) == 0.0
