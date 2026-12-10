from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_routes.audit import audit, iso
from app.auth import CurrentUser
from app.config import settings
from app.database import database_session, session_factory
from app.jobs import automatic_reconciliation, needs_provider_reconciliation, public_phase, unverified_video_failure, video_query_identity
from app.jobs import jobs as job_manager
from app.media_providers.errors import ProviderError
from app.media_providers.protocols import validate_media_job_source
from app.media_providers.recovery import query_provider_task, resume_generation, store_provider_result
from app.models import GenerationJobModel, ProjectModel, ProjectTaskModel, ShotAssetModel, StoryboardLineModel, UserModel, utcnow
from app.rbac import require_super_admin

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/jobs")
async def jobs(
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
    kind: str | None = None,
    status: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 50,
):
    """生成任务全量收集：含供应商 taskId，支持类型/状态/关键词筛选与分页"""
    require_super_admin(user)
    page = max(page, 1)
    page_size = min(max(page_size, 1), 200)
    conditions = [GenerationJobModel.deleted_at.is_(None)]
    if kind in {"image", "video"}:
        conditions.append(GenerationJobModel.kind == kind)
    review_phase = GenerationJobModel.phase.in_(("manual_review", "auto_reconciling"))
    auto_review = (GenerationJobModel.kind == "video") & (GenerationJobModel.status == "failed") & video_query_identity() & (review_phase | unverified_video_failure())
    if status == "auto_reconciling":
        conditions.append(auto_review)
    elif status == "manual_review":
        conditions.append(
            or_(
                review_phase,
                (GenerationJobModel.status == "failed") & GenerationJobModel.provider_task_id.isnot(None) & GenerationJobModel.error.contains("核查原任务"),
            )
            & ~func.coalesce(auto_review, False)
        )
    elif status:
        conditions.append(GenerationJobModel.status == status)
    if q and q.strip():
        term = f"%{q.strip()}%"
        conditions.append(or_(GenerationJobModel.id.ilike(term), GenerationJobModel.provider_task_id.ilike(term)))
    total = (await db.execute(select(func.count()).select_from(GenerationJobModel).where(*conditions))).scalar_one()
    stale_col = case(
        (
            (GenerationJobModel.status == "running") & GenerationJobModel.lease_expires_at.is_not(None) & (GenerationJobModel.lease_expires_at < utcnow()),
            True,
        ),
        else_=False,
    )
    rows = (
        await db.execute(
            select(GenerationJobModel, UserModel.username, stale_col.label("stale"))
            .join(UserModel, UserModel.id == GenerationJobModel.user_id, isouter=True)
            .where(*conditions)
            .order_by(GenerationJobModel.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    items = [
        {
            "id": j.id,
            "username": username,
            "kind": j.kind,
            "status": j.status,
            "progress": j.progress,
            "phase": public_phase(j),
            "workerId": j.worker_id,
            "provider": j.provider,
            "providerTaskId": j.provider_task_id,
            "model": (j.request or {}).get("model"),
            "storyboardLineId": j.storyboard_line_id,
            "error": j.error,
            "stale": bool(stale),
            "durationSeconds": round((j.finished_at - j.started_at).total_seconds()) if j.finished_at and j.started_at else None,
            "createdAt": iso(j.created_at),
            "finishedAt": iso(j.finished_at),
            "heartbeatAt": iso(j.heartbeat_at),
            "leaseExpiresAt": iso(j.lease_expires_at),
            "providerSubmittedAt": iso(j.provider_submitted_at),
        }
        for j, username, stale in rows
    ]
    return {"total": total, "page": page, "pageSize": page_size, "items": items}


class ReleaseReviewIn(BaseModel):
    reason: str = Field(min_length=5, max_length=2000)
    confirmed_not_accepted: bool


class ReleaseUserVideoReviewsIn(ReleaseReviewIn):
    username: str = Field(min_length=1, max_length=120)


@router.post("/jobs/release-user-video-reviews")
async def release_user_video_reviews(payload: ReleaseUserVideoReviewsIn, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    if not payload.confirmed_not_accepted or len(payload.reason.strip()) < 5 or not payload.username.strip():
        raise HTTPException(422, "请填写用户名、核查依据并确认平台未受理")
    job = GenerationJobModel
    line = StoryboardLineModel
    has_video = select(ShotAssetModel.id).where(ShotAssetModel.storyboard_line_id == line.id, ShotAssetModel.deleted_at.is_(None), ShotAssetModel.video_url != "").exists()
    candidates = list(
        await db.scalars(
            select(job.id)
            .join(UserModel, UserModel.id == job.user_id)
            .join(line, line.id == job.storyboard_line_id)
            .join(ProjectTaskModel, ProjectTaskModel.id == line.project_task_id)
            .join(ProjectModel, ProjectModel.id == ProjectTaskModel.project_id)
            .where(
                UserModel.username == payload.username.strip(),
                UserModel.deleted_at.is_(None),
                ProjectModel.user_id == UserModel.id,
                ProjectModel.deleted_at.is_(None),
                ProjectTaskModel.deleted_at.is_(None),
                line.deleted_at.is_(None),
                ~has_video,
                job.kind == "video",
                job.status == "failed",
                job.deleted_at.is_(None),
                job.phase.in_(("manual_review", "auto_reconciling")),
                or_(job.provider_task_id.is_(None), job.provider_task_id == ""),
                job.worker_id.is_(None),
            )
            .order_by(job.created_at, job.id)
        )
    )
    released, skipped = 0, 0
    for job_id in candidates:
        try:
            async with session_factory() as write_db:
                await release_job_review(job_id, payload, request, user, write_db)
        except HTTPException as exc:
            if exc.status_code not in {404, 409}:
                raise
            skipped += 1
        else:
            released += 1
    return {"released": released, "skipped": skipped}


@router.post("/jobs/{job_id}/release-review")
async def release_job_review(job_id: str, payload: ReleaseReviewIn, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    from ..redis_store import cache_job

    require_super_admin(user)
    if not payload.confirmed_not_accepted or len(payload.reason.strip()) < 5:
        raise HTTPException(422, "请确认平台未受理并填写核查依据")
    job = (await db.execute(select(GenerationJobModel).where(GenerationJobModel.id == job_id, GenerationJobModel.deleted_at.is_(None)).with_for_update())).scalar_one_or_none()
    if not job:
        raise HTTPException(404, "任务不存在")
    if job.status != "failed" or not needs_provider_reconciliation(job) or job.provider_task_id:
        raise HTTPException(409, "仅允许解除无平台工单号的待核对失败任务；已受理任务请同步")
    if job.worker_id and job.lease_expires_at and job.lease_expires_at > utcnow():
        raise HTTPException(409, "该工单正在核对，请稍后重试")
    before = {"phase": job.phase, "error": job.error}
    job.phase = "failed"
    job.error = "平台未受理，人工核查已解除限制，可重新生成"
    job.worker_id = job.lease_expires_at = job.reconciliation_next_at = None
    job.request = {**(job.request or {}), "_manualResolution": {"reason": payload.reason.strip(), "actor": user.id, "resolvedAt": utcnow().isoformat(), "before": before}}
    job.updated_at = utcnow()
    await audit(db, request, user, "job.release_review", "generation_job", job.id, before, job.request["_manualResolution"])
    await db.commit()
    await cache_job(job.id, job_manager._from_model(job).cache_snapshot())
    return {"id": job.id, "retryAllowed": True}


class AllowRetryWithUncertainSupplierIn(BaseModel):
    reason: str = Field(min_length=5, max_length=2000)
    acknowledge_possible_duplicate: bool


@router.post("/jobs/{job_id}/allow-retry-with-uncertain-supplier")
async def allow_retry_with_uncertain_supplier(
    job_id: str, payload: AllowRetryWithUncertainSupplierIn, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)
):
    from .. import all_in_one
    from ..redis_store import cache_job

    require_super_admin(user)
    if not payload.acknowledge_possible_duplicate or len(payload.reason.strip()) < 5:
        raise HTTPException(422, "请确认重复生成风险并填写授权依据")
    job = await db.get(GenerationJobModel, job_id)
    if not job or job.deleted_at:
        raise HTTPException(404, "任务不存在")
    platform_id = job.provider_task_id
    if job.kind != "video" or job.provider != "all-in-one" or not platform_id or job.status != "failed" or not needs_provider_reconciliation(job):
        raise HTTPException(409, "仅可处理已有平台工单的待核对视频")

    try:
        data = await all_in_one.query_task("video", platform_id, user_id=job.user_id)
    except Exception as exc:
        raise HTTPException(502, "未能核实平台原工单状态") from exc
    if (
        data.get("id") != platform_id
        or data.get("kind") != "video"
        or data.get("status") != "FAILED"
        or data.get("requires_reconciliation") is not True
        or data.get("provider_task_id")
        or data.get("resultUrls")
    ):
        raise HTTPException(409, "平台原工单不符合无渠道任务 ID 的人工核查条件")

    await db.refresh(job, with_for_update=True)
    if (
        job.deleted_at
        or job.provider_task_id != platform_id
        or job.status != "failed"
        or not needs_provider_reconciliation(job)
        or (job.worker_id and job.lease_expires_at and job.lease_expires_at > utcnow())
    ):
        raise HTTPException(409, "工单状态已变化，请刷新后再试")
    before = {"phase": job.phase, "error": job.error}
    decision = {"platformTaskId": platform_id, "reason": payload.reason.strip(), "actor": user.id, "resolvedAt": utcnow().isoformat(), "supplierAcceptance": "unknown"}
    job.phase = "failed"
    job.error = "管理员已授权重新生成，原平台工单仍待核账"
    job.worker_id = job.lease_expires_at = job.reconciliation_next_at = None
    job.request = {**(job.request or {}), "_adminRetryOverride": decision}
    await audit(db, request, user, "job.allow_retry_with_uncertain_supplier", "generation_job", job.id, before, decision)
    await db.commit()
    await cache_job(job.id, job_manager._from_model(job).cache_snapshot())
    return {"id": job.id, "retryAllowed": True}


@router.post("/jobs/{job_id}/sync")
async def sync_generation_job(job_id: str, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    """按供应商 taskId 主动对账：已成功则补落库资产挽回结果，已失败同步原因，供应商仍在跑而本机无协程则重新挂轮询"""
    require_super_admin(user)
    model = await db.get(GenerationJobModel, job_id)
    if not model or model.deleted_at is not None:
        raise HTTPException(404, "任务不存在")
    try:
        validate_media_job_source(model)
    except ProviderError as exc:
        raise HTTPException(422, str(exc)) from exc
    if model.kind == "image" and model.provider == "all-in-one" and model.status == "succeeded":
        from ..image_billing import refresh_image_bill

        try:
            action = await refresh_image_bill(db, model)
        except Exception as exc:
            raise HTTPException(502, "查询原平台工单结算失败") from exc
        await audit(db, request, user, "job.sync", "generation_job", job_id, after={"action": action})
        await db.commit()
        return {"action": action, "providerStatus": "SUCCEEDED"}
    if automatic_reconciliation(model):
        from ..video_reconciliation import reconcile_one

        result = await reconcile_one(job_id)
        await audit(db, request, user, "job.sync", "generation_job", job_id, after=result)
        await db.commit()
        return result
    if not model.provider_task_id:
        raise HTTPException(422, "该任务没有供应商任务ID，无法同步")
    if (settings.job_execution_mode == "worker" or model.worker_id) and model.status in {"queued", "running"}:
        # Only the worker pool claims live and expired leases; the API never borrows its worker_id.
        from ..redis_store import notify_worker
        from ..worker_queues import queue_for

        await notify_worker(queue_for(model.kind, model.request))
        return {"providerStatus": None, "action": "skipped", "detail": "原工单由 Worker 领取或恢复"}
    if job_manager.is_active(job_id):
        return {"providerStatus": None, "action": "skipped", "detail": "任务正在本机执行中，无需同步"}
    try:
        from ..generation_context import run_with_context

        async def query_in_owner_context(_job):
            return await query_provider_task(model.kind, model.provider_task_id, model.provider)

        data = await run_with_context(model, query_in_owner_context)
    except Exception as exc:
        raise HTTPException(502, f"查询供应商失败：{str(exc)[:300]}") from exc
    provider_status = str(data.get("status") or data.get("task_status") or "").upper()
    succeeded = provider_status in {"SUCCESS", "SUCCEEDED", "SUCCEED", "COMPLETED", "READY"}
    failed = provider_status in {"FAILED", "CANCELLED", "CANCELED", "ERROR", "REQUEST MODERATED", "CONTENT MODERATED"} or "FAIL" in provider_status
    action = "unchanged"
    from ..all_in_one import confirmed_failure, confirmed_generation_failure

    if model.provider == "all-in-one" and model.kind == "video" and data.get("id") != model.provider_task_id:
        raise HTTPException(502, "平台响应与原工单 ID 不一致")
    confirmed = confirmed_generation_failure if model.kind == "video" else confirmed_failure
    if failed and model.provider == "all-in-one" and not confirmed(model.provider_task_id, data):
        await db.refresh(model, with_for_update=True)
        snapshot = model.request or {}
        if (
            model.status != "succeeded"
            and not model.worker_id
            and snapshot.get("_verifiedFailureTaskId") != model.provider_task_id
            and (snapshot.get("_adminRetryOverride") or {}).get("platformTaskId") != model.provider_task_id
        ):
            from ..jobs import record_media_usage

            model.status, model.phase = "failed", "manual_review"
            model.error = "平台已受理，结果或费用待核对，请核查原任务"
            model.request = {**(model.request or {}), "_providerTerminalResponse": data}
            await record_media_usage(
                db, model, data.get("usage") or {}, model.provider_task_id, f"generation_{model.kind}_failed", model.provider, (model.request or {}).get("model", "")
            )
            action = "requires_reconciliation"
    elif succeeded and model.status != "succeeded":
        job = await job_manager.get(job_id)
        if job:
            result = await store_provider_result(job, data)
            await job_manager.finalize_success(job, result)
            action = "recovered"
    elif failed and model.status != "failed" and not (model.kind == "video" and model.provider == "all-in-one" and model.status == "succeeded"):
        job = await job_manager.get(job_id)
        if job:
            await job_manager.finalize_failure(job, str(data.get("failReason") or f"供应商任务状态：{provider_status}"))
            action = "failed"
    elif (succeeded or failed) and model.provider == "all-in-one" and model.kind == "video":
        from ..video_billing import apply_platform_video_bill

        action = await apply_platform_video_bill(db, model.id, model.provider_task_id, data)
    elif not succeeded and not failed and model.status in {"queued", "running"}:
        if await job_manager.resume_one(job_id, resume_generation):
            action = "resumed"
    await audit(db, request, user, "job.sync", "generation_job", job_id, after={"providerStatus": provider_status, "action": action})
    await db.commit()
    return {"providerStatus": provider_status, "action": action, "progress": data.get("progress")}
