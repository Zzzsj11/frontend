from __future__ import annotations

import argparse
import asyncio
import logging
import os
import random
import signal
import socket
import uuid
from datetime import timedelta

import httpx
from sqlalchemy import select, update

from .config import settings, validate_runtime_security
from .database import close_database, init_database, session_factory
from .jobs import jobs
from .models import GenerationJobModel, WorkerInstanceModel, utcnow
from .redis_store import close_redis, wait_for_worker_wakeup
from .worker_claims import _claim, _claim_batch
from .worker_recovery import _recover_stale
from .worker_runners import _runner

logger = logging.getLogger("mvagent.worker")


STALE_RECOVERY_INTERVAL_SECONDS = 15


async def serve(kinds: tuple[str, ...], providers: tuple[str, ...], concurrency: int, queue: str = "", *, stop: asyncio.Event | None = None) -> None:
    validate_runtime_security()
    await init_database()
    worker_id = f"worker-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    version = os.getenv("RELEASE_VERSION", "development")
    async with session_factory() as session:
        session.add(
            WorkerInstanceModel(
                id=worker_id,
                hostname=socket.gethostname(),
                pid=os.getpid(),
                version=version,
                kinds=list(kinds),
                providers=list(providers),
                status="running",
                active_job_count=0,
            )
        )
        await session.commit()
    resumed, failed = await _recover_stale(kinds, providers, queue)
    if resumed or failed:
        logger.warning("recovered stale jobs: resumed=%s failed=%s", resumed, failed)
    standalone = stop is None
    if stop is None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for name in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(name, stop.set)
    active: set[asyncio.Task] = set()
    owned = {}

    async def renew_leases():
        while True:
            await asyncio.sleep(max(5, min(30, settings.worker_stale_seconds / 3)))
            ids = list(owned)
            for start in range(0, len(ids), 128):
                chunk = ids[start : start + 128]
                now = utcnow()
                try:
                    async with session_factory.begin() as db:
                        renewed = set(
                            await db.scalars(
                                update(GenerationJobModel)
                                .where(GenerationJobModel.id.in_(chunk), GenerationJobModel.worker_id == worker_id, GenerationJobModel.status == "running")
                                .values(heartbeat_at=now, lease_expires_at=now + timedelta(seconds=settings.worker_stale_seconds))
                                .returning(GenerationJobModel.id)
                            )
                        )
                    # A terminal row may still be completing billing in its owning task.
                    missing = set(chunk) - renewed
                    if missing:
                        async with session_factory() as db:
                            lost = await db.scalars(
                                select(GenerationJobModel.id).where(
                                    GenerationJobModel.id.in_(missing),
                                    GenerationJobModel.status.in_(("queued", "running")),
                                    GenerationJobModel.worker_id.is_distinct_from(worker_id),
                                )
                            )
                            for jid in lost:
                                if jid in owned:
                                    owned[jid].cancel()
                except Exception:
                    logger.exception("工单批量续租失败，将重试")

    async def update_instance(status: str | None = None) -> None:
        async with session_factory() as session:
            instance = await session.get(WorkerInstanceModel, worker_id)
            if not instance:
                return
            now = utcnow()
            instance.last_heartbeat_at = now
            instance.active_job_count = len(owned)
            if status:
                instance.status = status
                if status == "draining" and not instance.draining_at:
                    instance.draining_at = now
                if status == "drained":
                    instance.stopped_at = now
            await session.commit()

    async def instance_heartbeat() -> None:
        while True:
            try:
                await update_instance()
            except Exception:
                logger.exception("Worker 实例心跳失败，将重试")
            await asyncio.sleep(max(5.0, min(15.0, settings.worker_stale_seconds / 3)))

    instance_heartbeat_task = asyncio.create_task(instance_heartbeat())

    lease_task = asyncio.create_task(renew_leases())

    async def execute(job):
        try:
            await jobs.run_claimed(job, _runner(job))
        finally:
            owned.pop(job.id, None)

    from . import all_in_one
    from .image_billing import poll_image_bills
    from .redis_store import notify_worker
    from .worker_queues import VIDEO_QUEUES

    poll_client = httpx.AsyncClient(timeout=60, limits=httpx.Limits(max_connections=320, max_keepalive_connections=256))
    traffic_token = all_in_one._video_traffic.set(all_in_one.VideoTraffic())
    client_token = all_in_one._poll_client.set(poll_client)
    queues = (queue,) if queue else tuple(q for k in kinds for q in (VIDEO_QUEUES if k == "video" else (k,)))
    local_ready = asyncio.Event()

    def release_submission():
        task = asyncio.current_task()
        if task in active:
            active.discard(task)
            local_ready.set()

    # Waiting jobs still count against the durable model quota and are renewed in
    # batches. An additional per-process bound also covers unpooled/legacy jobs.
    waiting_limit = max(concurrency, settings.video_total_slots if "video" in kinds else 500)
    polling = all_in_one.PlatformPolling(release_submission, 30 if "video" in kinds else 10)
    polling_token = all_in_one._worker_polling.set(polling)

    def completed(task):
        active.discard(task)
        local_ready.set()

    billing_task = asyncio.create_task(poll_image_bills()) if "image" in kinds and (not providers or "all-in-one" in providers) else None

    async def recover_expired():
        while True:
            await asyncio.sleep(STALE_RECOVERY_INTERVAL_SECONDS * random.uniform(0.9, 1.1))
            try:
                resumed, _ = await _recover_stale(kinds, providers, queue)
                if resumed:
                    local_ready.set()
            except Exception:
                logger.exception("过期工单巡检失败，将重试")

    recovery_task = asyncio.create_task(recover_expired())
    try:
        while not stop.is_set():
            local_ready.clear()
            if len(active) < concurrency and len(owned) < waiting_limit:
                try:
                    if concurrency == 1:
                        job = await _claim(kinds, providers, worker_id, queue)
                        batch = [job] if job else []
                    else:
                        batch = await _claim_batch(kinds, providers, worker_id, queue, min(concurrency - len(active), waiting_limit - len(owned)))
                except Exception:
                    logger.exception("领取工单失败，将重试")
                    await asyncio.sleep(max(0.05, min(5.0, settings.worker_poll_seconds)))
                    batch = []
                for job in batch:
                    task = asyncio.create_task(execute(job))
                    owned[job.id] = task
                    active.add(task)
                    task.add_done_callback(completed)
                if batch:
                    if len(batch) == 32 or len(active) == concurrency:
                        from .worker_queues import queue_for

                        for target in {queue_for(job.kind, job.request) for job in batch}:
                            await notify_worker(target)
                    continue
            timeout = settings.worker_poll_seconds + random.uniform(1, 10)
            waiting = {asyncio.create_task(stop.wait()), asyncio.create_task(local_ready.wait())}
            if len(active) < concurrency and len(owned) < waiting_limit:
                waiting.add(asyncio.create_task(wait_for_worker_wakeup(timeout, queues)))
            _, pending = await asyncio.wait(waiting, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            for item in pending:
                item.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
    finally:
        recovery_task.cancel()
        await asyncio.gather(recovery_task, return_exceptions=True)
        if billing_task:
            billing_task.cancel()
            await asyncio.gather(billing_task, return_exceptions=True)
        await update_instance("draining")
        if owned:
            await asyncio.gather(*list(owned.values()), return_exceptions=True)
        lease_task.cancel()
        await asyncio.gather(lease_task, return_exceptions=True)
        await update_instance("drained")
        instance_heartbeat_task.cancel()
        await asyncio.gather(instance_heartbeat_task, return_exceptions=True)
        if standalone:
            await close_redis()
        all_in_one._worker_polling.reset(polling_token)
        all_in_one._video_traffic.reset(traffic_token)
        all_in_one._poll_client.reset(client_token)
        await poll_client.aclose()
        if standalone:
            await close_database()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--kinds", default="image,video")
    parser.add_argument("--video-queue", choices=("video:wan", "video:seedance", "video:other"), default="")
    parser.add_argument("--providers", default="")
    parser.add_argument("--concurrency", type=int, default=1)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    asyncio.run(
        serve(
            tuple(value for value in args.kinds.split(",") if value),
            tuple(value for value in args.providers.split(",") if value),
            max(1, args.concurrency),
            args.video_queue,
        )
    )


if __name__ == "__main__":
    main()
