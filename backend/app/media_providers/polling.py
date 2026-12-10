from __future__ import annotations

import asyncio
import math
import time
import weakref
from collections import deque
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx

from app import config as app_config
from app.error_logging import _redact
from app.jobs import Job, jobs
from app.media_providers import errors as provider_errors
from app.media_providers import protocols

# gpt-image-2 的业务终止线：供应商受理后 10 分钟仍未进入终态即失败。
IMAGE_POLL_TIMEOUT_SECONDS = 10 * 60


VIDEO_POLL_TIMEOUT_SECONDS = 20 * 60


H3_POLL_INTERVAL_SECONDS = 15


POLL_INTERVAL_SECONDS = 30


POLL_MAX_CONSECUTIVE_ERRORS = 5


POLL_SCHEDULER_TICK_SECONDS = 1.0


async def _query_task(client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> dict[str, Any]:
    response = await client.get(url, headers=headers)
    provider_errors._raise_for_status(response)
    return protocols._unwrap(response.json())


async def _poll(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    job: Job,
    *,
    timeout_seconds: int,
    interval_seconds: int = POLL_INTERVAL_SECONDS,
) -> dict[str, Any]:
    """轮询供应商任务至终态。生成任务昂贵：瞬时网络/5xx 抖动连续 5 次才判败，不轻易放弃已计费任务"""
    deadline = time.monotonic() + timeout_seconds
    consecutive_errors = 0
    while time.monotonic() < deadline:
        await asyncio.sleep(interval_seconds)
        try:
            data = await _query_task(client, url, headers)
        except Exception as exc:
            consecutive_errors += 1
            if consecutive_errors >= POLL_MAX_CONSECUTIVE_ERRORS:
                raise provider_errors.ProviderError(f"查询生成状态连续失败：{str(exc)[:500]}") from exc
            continue
        consecutive_errors = 0
        status = str(data.get("status", "")).upper()
        await jobs.update_progress(job, int(data.get("progress") or job.progress + 2))
        # 旧版任务报文成功为 SUCCESS，V3 Seedance 报文为 succeeded；失败原因分别在 failReason / error.message
        if status in {"SUCCESS", "SUCCEEDED", "COMPLETED"}:
            return data
        if status in {"FAILED", "CANCELLED"} or "FAIL" in status:
            raise provider_errors._task_failure(data, status)
    raise provider_errors.ProviderError("生成任务超时，请稍后查询")


def _poll_batch_size(active_count: int, coverage_seconds: int = POLL_INTERVAL_SECONDS) -> int:
    """将活跃任务均匀分散到一个轮询周期内。

    例如 200 个任务、30 秒一轮，每秒查 ceil(200 / 30) = 7 个。
    """
    if active_count <= 0:
        return 0
    return max(1, math.ceil(active_count / max(1, coverage_seconds)))


@dataclass
class _ScheduledPoll:
    job: Job
    url: str
    headers: dict[str, str]
    deadline: float
    future: asyncio.Future[dict[str, Any]]
    consecutive_errors: int = 0
    timeout_error: str = "生成任务超时，请稍后查询"


class ProviderPollScheduler:
    """进程内全局时间轮：单客户端、小批次、公平轮询所有上游任务。"""

    def __init__(self, *, tick_seconds: float = POLL_SCHEDULER_TICK_SECONDS, coverage_seconds: int = POLL_INTERVAL_SECONDS) -> None:
        self.tick_seconds = tick_seconds
        self.coverage_seconds = coverage_seconds
        self._entries: dict[str, _ScheduledPoll] = {}
        self._queue: deque[str] = deque()
        self._runner: asyncio.Task[None] | None = None
        self._round_remaining = 0
        self._round_batch_size = 0

    @property
    def active_count(self) -> int:
        return len(self._entries)

    def batch_size(self) -> int:
        return _poll_batch_size(self.active_count, self.coverage_seconds)

    async def watch(
        self,
        url: str,
        headers: dict[str, str],
        job: Job,
        *,
        timeout_seconds: float,
        timeout_error: str = "生成任务超时，请稍后查询",
    ) -> dict[str, Any]:
        if job.id in self._entries:
            raise provider_errors.ProviderError(f"生成任务已在轮询：{job.id}")
        future = asyncio.get_running_loop().create_future()
        self._entries[job.id] = _ScheduledPoll(
            job,
            url,
            headers,
            time.monotonic() + max(0, timeout_seconds),
            future,
            timeout_error=timeout_error,
        )
        self._queue.append(job.id)
        if self._runner is None or self._runner.done():
            self._runner = asyncio.create_task(self._run())
        try:
            return await future
        finally:
            self._remove(job.id, future)

    def _remove(self, job_id: str, future: asyncio.Future | None = None) -> None:
        entry = self._entries.get(job_id)
        if entry and (future is None or entry.future is future):
            self._entries.pop(job_id, None)

    def _take_batch(self) -> list[_ScheduledPoll]:
        if self._round_remaining <= 0:
            self._round_remaining = len(self._queue)
            self._round_batch_size = _poll_batch_size(self._round_remaining, self.coverage_seconds)
        batch: list[_ScheduledPoll] = []
        take_count = min(self._round_batch_size, self._round_remaining, len(self._queue))
        for _ in range(take_count):
            job_id = self._queue.popleft()
            self._round_remaining -= 1
            entry = self._entries.get(job_id)
            if entry is not None:
                batch.append(entry)
        return batch

    async def _run(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                while self._entries:
                    await asyncio.sleep(self.tick_seconds)
                    now = time.monotonic()
                    for job_id, entry in list(self._entries.items()):
                        if now >= entry.deadline:
                            self._finish_observation_error(entry, entry.timeout_error)
                    batch = self._take_batch()
                    if batch:
                        results = await asyncio.gather(*(self._query_one(client, entry) for entry in batch), return_exceptions=True)
                        for entry, result in zip(batch, results, strict=True):
                            if isinstance(result, asyncio.CancelledError):
                                self._finish_error(entry.job.id, provider_errors.ProviderError("该任务的轮询已取消"))
                            elif isinstance(result, Exception):
                                self._finish_error(entry.job.id, result)
        except asyncio.CancelledError:
            for job_id in list(self._entries):
                self._finish_error(job_id, provider_errors.ProviderError("轮询调度已取消"))
            raise
        except Exception as exc:
            for job_id in list(self._entries):
                self._finish_error(job_id, provider_errors.ProviderError(f"轮询调度异常：{_redact(str(exc))}"))
        finally:
            self._runner = None
            if self._entries:
                # 客户端关闭的 await 窗口仍可能注册新任务，不能留在已退出的调度器中。
                self._runner = asyncio.create_task(self._run())
            else:
                self._queue.clear()
                self._round_remaining = self._round_batch_size = 0

    async def _query_one(self, client: httpx.AsyncClient, entry: _ScheduledPoll) -> None:
        job_id = entry.job.id
        if job_id not in self._entries:
            return
        try:
            data = await _query_task(client, entry.url, entry.headers)
        except Exception as exc:
            entry.consecutive_errors += 1
            if entry.consecutive_errors >= POLL_MAX_CONSECUTIVE_ERRORS:
                self._finish_observation_error(entry, f"查询生成状态连续失败：{str(exc)[:500]}")
            else:
                self._queue.append(job_id)
            return

        entry.consecutive_errors = 0
        status = str(data.get("status", "")).upper()
        await jobs.update_progress(entry.job, int(data.get("progress") or entry.job.progress + 2))
        if status in {"SUCCESS", "SUCCEEDED", "COMPLETED"}:
            self._finish_result(job_id, data)
            return
        if status in {"FAILED", "CANCELLED"} or "FAIL" in status:
            self._finish_error(job_id, provider_errors._task_failure(data, status))
            return
        self._queue.append(job_id)

    def _finish_observation_error(self, entry: _ScheduledPoll, message: str) -> None:
        error = provider_errors.ProviderError(message)
        if entry.job.kind == "image" and entry.job.provider_task_id:
            error.requires_reconciliation = True
        self._finish_error(entry.job.id, error)

    def _finish_result(self, job_id: str, data: dict[str, Any]) -> None:
        entry = self._entries.pop(job_id, None)
        if entry and not entry.future.done():
            entry.future.set_result(data)

    def _finish_error(self, job_id: str, error: Exception) -> None:
        entry = self._entries.pop(job_id, None)
        if entry and not entry.future.done():
            entry.future.set_exception(error)


_poll_schedulers: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, ProviderPollScheduler] = weakref.WeakKeyDictionary()


_result_semaphores: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Semaphore]] = weakref.WeakKeyDictionary()


def _poll_scheduler() -> ProviderPollScheduler:
    # pytest 会创建多个 event loop；按 loop 隔离，也避免 future 跨 loop 绑定。
    loop = asyncio.get_running_loop()
    scheduler = _poll_schedulers.get(loop)
    if scheduler is None:
        scheduler = ProviderPollScheduler()
        _poll_schedulers[loop] = scheduler
    return scheduler


async def _poll_scheduled(
    url: str,
    headers: dict[str, str],
    job: Job,
    *,
    timeout_seconds: float,
    timeout_error: str = "生成任务超时，请稍后查询",
) -> dict[str, Any]:
    return await _poll_scheduler().watch(url, headers, job, timeout_seconds=timeout_seconds, timeout_error=timeout_error)


def _remaining_provider_timeout(job: Job, timeout_seconds: int) -> float:
    """恢复轮询时仍以首次供应商受理时间计时，重启不能刷新超时预算。"""
    if job.provider_submitted_at is None:
        return float(timeout_seconds)
    return max(0.0, timeout_seconds - (time.time() - job.provider_submitted_at))


def _remaining_video_job_timeout(job: Job) -> float:
    """Keep the original execution/polling budget across lease recovery and queue delays."""
    from app.generation_constraints import video_job_timeout_seconds

    timeout_seconds = video_job_timeout_seconds(job.provider, job.request)
    start = job.provider_submitted_at or job.started_at
    if start is None and (job.provider_task_id or job.status == "running"):
        start = job.created_at  # Historical rows without execution timestamps.
    return max(0.0, timeout_seconds - (time.time() - start)) if start else float(timeout_seconds)


def _result_semaphore(kind: str) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    slots = _result_semaphores.get(loop)
    if slots is None:
        slots = {
            "image": asyncio.Semaphore(app_config.settings.image_result_processing_concurrency),
            "video": asyncio.Semaphore(app_config.settings.video_result_processing_concurrency),
        }
        _result_semaphores[loop] = slots
    return slots[kind]


async def _video_task_updates(
    job: Job,
    query: Callable[[], Awaitable[dict[str, Any]]],
    label: str,
    *,
    errors: tuple[type[Exception], ...] = (httpx.HTTPError, ValueError, provider_errors.ProviderError),
) -> AsyncIterator[dict[str, Any]]:
    """历史协议共享超时/重试调度，各协议仅解释自己的终态和结果。"""
    deadline = time.monotonic() + _remaining_video_job_timeout(job)
    consecutive_errors = 0
    while time.monotonic() < deadline:
        await asyncio.sleep(H3_POLL_INTERVAL_SECONDS)
        try:
            task = await query()
        except errors as exc:
            consecutive_errors += 1
            if consecutive_errors >= POLL_MAX_CONSECUTIVE_ERRORS:
                raise provider_errors.ProviderError(f"{label} 状态查询连续失败：{exc}") from exc
            continue
        consecutive_errors = 0
        yield task
    raise provider_errors.ProviderError("视频生成超过20分钟，已判定失败，请重新生成")
