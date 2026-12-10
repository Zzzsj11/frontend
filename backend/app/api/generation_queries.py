from __future__ import annotations

import asyncio

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.events import sse
from app.auth import CurrentUser, stream_session_active
from app.database import database_session
from app.job_runtime.status_reads import active_task_snapshots, read_job, read_statuses
from app.jobs import jobs, needs_provider_reconciliation
from app.models import GenerationJobModel, ProjectTaskModel, utcnow
from app.project_access import owned_task_query
from app.schemas import GenerationObservedRequest, GenerationStatusBatchRequest

router = APIRouter()


@router.get("/api/generations/{job_id}")
async def get_generation(job_id: str, user: CurrentUser) -> dict:
    snapshot = await read_job(job_id, user.id)
    if not snapshot:
        raise HTTPException(404, "生成任务不存在")
    return snapshot


@router.post("/api/generations/{job_id}/check-image")
async def check_image_generation(job_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    """Resume a known supplier task without submitting or consuming quota."""
    from app.media_providers.recovery import check_existing_image

    from .. import all_in_one
    from ..agent_attribution import attribution_context

    owned = select(GenerationJobModel).where(
        GenerationJobModel.id == job_id,
        GenerationJobModel.user_id == user.id,
        GenerationJobModel.kind == "image",
        GenerationJobModel.deleted_at.is_(None),
    )
    row = await db.scalar(owned)
    if row is None:
        raise HTTPException(404, "图片生成任务不存在")
    job = jobs._from_model(row)
    if job.status != "failed" or not needs_provider_reconciliation(job):
        return job.public()
    task_id = job.provider_task_id
    provider = job.provider or (job.request or {}).get("_provider")
    if not task_id and provider == all_in_one.PROVIDER and job.idempotency_key:
        async with httpx.AsyncClient(timeout=8) as client:
            request = job.request or {}
            model = request.get("_providerModelId") or all_in_one.upstream_model(request.get("model", ""))

            with attribution_context(row.generation_origin or "business", row.agent_name or "", row.agent_run_id or "", row.test_run_id or ""):
                headers = all_in_one.headers(user_id=job.user_id, idempotency_key=job.idempotency_key)
                found = await all_in_one._lookup_submission(client, headers, model)
            task_id = found.json()["id"] if found is not None else None
    if not task_id:
        return job.public()

    row = await db.scalar(owned.with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(404, "图片生成任务不存在")
    if row.status != "failed" or not needs_provider_reconciliation(row):
        return jobs._from_model(row).public()
    row.provider = provider
    row.provider_task_id = task_id
    row.status, row.phase, row.error = "queued", "queued", None
    row.request = {**(row.request or {}), "_checkOriginalImage": True}
    row.finished_at = None
    row.worker_id = row.heartbeat_at = row.lease_expires_at = None
    recovered = jobs._from_model(row)
    await db.commit()
    await jobs.dispatch(recovered, check_existing_image)
    return recovered.public()


@router.post("/api/generations/status")
async def get_generation_status_batch(payload: GenerationStatusBatchRequest, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> list[dict]:
    """单次读取一组媒体任务状态，避免大批量生成时逐任务轮询压垮 API。"""
    return await read_statuses(db, user.id, list(dict.fromkeys(payload.ids)))


@router.post("/api/generations/observed")
async def acknowledge_generation_results(payload: GenerationObservedRequest, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    """Browser acknowledgement after a terminal result has crossed the response boundary."""
    now = utcnow()
    result = await db.execute(
        update(GenerationJobModel)
        .where(
            GenerationJobModel.id.in_(list(dict.fromkeys(payload.ids))),
            GenerationJobModel.user_id == user.id,
            GenerationJobModel.status.in_(("succeeded", "failed", "cancelled")),
            GenerationJobModel.first_result_observed_at.is_(None),
            GenerationJobModel.deleted_at.is_(None),
        )
        .values(first_result_observed_at=now, updated_at=now)
    )
    await db.commit()
    return {"observed": result.rowcount}


@router.get("/api/tasks/{task_id}/generations/active")
async def list_active_task_generations(task_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> list[dict]:
    """任务下仍在排队/执行中的媒体生成任务（页面刷新后前端据此恢复等待态）"""
    if not await db.scalar(owned_task_query(user.id, task_id).with_only_columns(ProjectTaskModel.id)):
        raise HTTPException(404, "子项目不存在")
    return await active_task_snapshots(db, user.id, task_id)


@router.get("/api/generations/{job_id}/events")
async def generation_events(job_id: str, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> StreamingResponse:
    await db.close()
    if not await read_job(job_id, user.id):
        raise HTTPException(404, "生成任务不存在")

    async def stream():
        last = None
        while not await request.is_disconnected() and await stream_session_active(request, user.id):
            snapshot = await read_job(job_id, user.id)
            if not snapshot:
                return
            marker = (snapshot["status"], snapshot["phase"], snapshot["progress"], snapshot["updated_at"])
            if marker != last:
                yield sse({"type": "job", "job": snapshot})
                last = marker
            if snapshot["status"] in {"succeeded", "failed", "cancelled"}:
                return
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
