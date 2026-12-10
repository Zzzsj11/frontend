from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import case, false, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.admin_routes.audit import audit, iso
from app.auth import CurrentUser
from app.database import database_session
from app.generation_timing import generation_elapsed_seconds
from app.jobs import jobs as job_manager
from app.models import DigitalHumanModel, GenerationJobModel, ProjectModel, ProjectTaskModel, TokenUsageModel, UserModel, VideoBillingRecordModel
from app.rbac import require_super_admin
from app.video_billing import run_video_billing_reconciliation, video_discount_label, video_discount_rate

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/image-billing")
async def image_billing(
    user: CurrentUser, db: AsyncSession = Depends(database_session), username: str = "", origin: str = "", offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)
):
    require_super_admin(user)
    bill = TokenUsageModel.raw_usage["platformBilling"]
    q = (
        select(
            UserModel.username,
            TokenUsageModel.generation_job_id,
            TokenUsageModel.model,
            TokenUsageModel.agent_name,
            TokenUsageModel.agent_run_id,
            TokenUsageModel.generation_origin,
            bill["status"].as_string(),
            bill["points"].as_string(),
        )
        .join(UserModel, UserModel.id == TokenUsageModel.user_id)
        .where(TokenUsageModel.deleted_at.is_(None), UserModel.deleted_at.is_(None), TokenUsageModel.operation == "generation_image", TokenUsageModel.provider == "all-in-one")
    )
    if username:
        q = q.where(UserModel.username == username)
    if origin:
        q = q.where(TokenUsageModel.generation_origin == origin)
    rows = (await db.execute(q.order_by(TokenUsageModel.created_at.desc(), TokenUsageModel.id).offset(offset).limit(limit))).all()
    return [
        dict(username=name, jobId=job, model=model, agentName=agent, agentRunId=run, origin=source, billingStatus=status, points=points if status == "settled" else None)
        for name, job, model, agent, run, source, status, points in rows
    ]


@router.get("/usage")
async def usage(user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    rows = (
        await db.execute(
            select(
                TokenUsageModel.model,
                TokenUsageModel.provider,
                func.sum(TokenUsageModel.input_tokens),
                func.sum(TokenUsageModel.output_tokens),
                func.sum(TokenUsageModel.total_tokens),
                func.count(),
            )
            .where(TokenUsageModel.deleted_at.is_(None))
            .group_by(TokenUsageModel.model, TokenUsageModel.provider)
        )
    ).all()
    return [{"model": r[0], "provider": r[1], "inputTokens": r[2] or 0, "outputTokens": r[3] or 0, "totalTokens": r[4] or 0, "calls": r[5]} for r in rows]


def _money(value) -> float:
    return round(float(value or 0), 8)


def _video_rate_json(record: VideoBillingRecordModel) -> dict:
    unit_price = _money(record.unit_price)
    discount_rate = video_discount_rate(model=record.model, provider=record.provider)
    discount_label = video_discount_label(model=record.model, provider=record.provider)
    list_unit_price = _money(Decimal(str(unit_price)) / discount_rate) if unit_price and discount_rate < 1 else unit_price
    unit_label = "积分" if record.usage_type == "platform_points" else "100万 Token" if record.usage_type == "completion_tokens" else "秒"
    if record.billing_status == "pending":
        rate_label = "待平台结算，预占不是扣费"
    elif record.billing_status == "expired":
        rate_label = "结算已过期，预占已释放，金额待核实"
    elif not unit_price:
        rate_label = "暂不计费"
    elif discount_label:
        rate_label = f"¥{unit_price:g} / {unit_label}（原价 ¥{list_unit_price:g}，{discount_label}）"
    else:
        rate_label = f"¥{unit_price:g} / {unit_label}"
    return {
        "unitPrice": unit_price,
        "listUnitPrice": list_unit_price,
        "discountRate": float(discount_rate),
        "discountLabel": discount_label,
        "rateLabel": rate_label,
    }


@router.get("/video-billing")
async def video_billing(
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
    status: str = "",
    model: str = "",
    origin: str = "",
    q: str = "",
    limit: int = 50,
    offset: int = 0,
):
    require_super_admin(user)
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    conditions = [VideoBillingRecordModel.deleted_at.is_(None)]
    if status == "failed":
        conditions.append(VideoBillingRecordModel.is_failed.is_(True))
    elif status:
        conditions.append(VideoBillingRecordModel.billing_status == status)
    if origin:
        conditions.append(GenerationJobModel.generation_origin == origin)
    if q.strip():
        needle = f"%{q.strip()}%"
        conditions.append(
            or_(UserModel.username.ilike(needle), ProjectModel.name.ilike(needle), ProjectTaskModel.title.ilike(needle), VideoBillingRecordModel.generation_job_id.ilike(needle))
        )

    def filtered_bills(*columns, names=False, filter_model=True):
        query = select(*columns).select_from(VideoBillingRecordModel).join(GenerationJobModel, GenerationJobModel.id == VideoBillingRecordModel.generation_job_id)
        if names or q.strip():
            query = (
                query.outerjoin(UserModel, UserModel.id == VideoBillingRecordModel.user_id)
                .outerjoin(ProjectModel, ProjectModel.id == VideoBillingRecordModel.project_id)
                .outerjoin(ProjectTaskModel, ProjectTaskModel.id == VideoBillingRecordModel.project_task_id)
            )
        if filter_model and model:
            query = query.where(VideoBillingRecordModel.model == model)
        return query.where(*conditions)

    job = GenerationJobModel
    joined = filtered_bills(
        VideoBillingRecordModel,
        UserModel.username,
        ProjectModel.name.label("project_name"),
        ProjectTaskModel.title.label("task_title"),
        job.generation_origin,
        job.agent_name,
        job.agent_run_id,
        job.test_run_id,
        job.created_at,
        job.started_at,
        job.finished_at,
        job.result["duration"].label("result_duration"),
        job.request["duration"].label("request_duration"),
        job.result["providerResolution"].label("provider_resolution"),
        job.result["actualWidth"].label("actual_width"),
        job.result["actualHeight"].label("actual_height"),
        job.result["fps"].label("fps"),
        names=True,
    ).options(defer(VideoBillingRecordModel.raw_usage, raiseload=True))
    rows = await db.execute(joined.order_by(VideoBillingRecordModel.completed_at.desc(), VideoBillingRecordModel.id).offset(offset).limit(limit))
    items = []
    for row in rows:
        record = row[0]
        duration = _money(row.result_duration or row.request_duration)
        items.append(
            {
                "id": record.id,
                "generationJobId": record.generation_job_id,
                "generationOrigin": row.generation_origin,
                "agentName": row.agent_name,
                "agentRunId": row.agent_run_id,
                "testRunId": row.test_run_id,
                "userId": record.user_id,
                "username": row.username or "-",
                "projectId": record.project_id,
                "projectName": row.project_name or "-",
                "projectTaskId": record.project_task_id,
                "taskTitle": row.task_title or "-",
                "provider": record.provider,
                "model": record.model,
                "resolution": record.resolution,
                "providerResolution": str(row.provider_resolution or ""),
                "actualWidth": row.actual_width,
                "actualHeight": row.actual_height,
                "fps": row.fps,
                "durationSeconds": duration,
                "generationElapsedSeconds": generation_elapsed_seconds(
                    created_at=row.created_at,
                    started_at=row.started_at,
                    finished_at=row.finished_at,
                ),
                "generationStatus": record.generation_status,
                "isFailed": record.is_failed,
                "billingStatus": record.billing_status,
                "usageType": record.usage_type,
                "usageQuantity": _money(record.usage_quantity),
                "usageUnit": record.usage_unit,
                **_video_rate_json(record),
                "amount": _money(record.amount),
                "currency": record.currency,
                "completedAt": iso(record.completed_at),
            }
        )
    aggregate = (
        await db.execute(
            filtered_bills(
                func.count(VideoBillingRecordModel.id),
                func.coalesce(func.sum(VideoBillingRecordModel.amount), 0),
                func.sum(case((VideoBillingRecordModel.billing_status == "priced", 1), else_=0)),
                func.sum(case((VideoBillingRecordModel.is_failed.is_(True), 1), else_=0)),
                func.coalesce(func.sum(case((VideoBillingRecordModel.is_failed.is_(True), VideoBillingRecordModel.amount), else_=0)), 0),
                func.sum(case((VideoBillingRecordModel.billing_status == "excluded", 1), else_=0)),
                func.sum(case((VideoBillingRecordModel.billing_status.in_(["unpriced", "pending"]), 1), else_=0)),
                func.sum(case((VideoBillingRecordModel.billing_status == "no_usage", 1), else_=0)),
                func.sum(case((GenerationJobModel.generation_origin == "agent_test", 1), else_=0)),
                func.sum(case((GenerationJobModel.generation_origin == "business", 1), else_=0)),
            )
        )
    ).one()
    models = list(
        (
            await db.execute(
                filtered_bills(VideoBillingRecordModel.model, filter_model=False).where(VideoBillingRecordModel.model != "").distinct().order_by(VideoBillingRecordModel.model)
            )
        ).scalars()
    )
    return {
        "total": int(aggregate[0] or 0),
        "items": items,
        "models": models,
        "summary": {
            "totalAmount": _money(aggregate[1]),
            "pricedRecords": int(aggregate[2] or 0),
            "failedRecords": int(aggregate[3] or 0),
            "failedAmount": _money(aggregate[4]),
            "excludedRecords": int(aggregate[5] or 0),
            "unpricedRecords": int(aggregate[6] or 0),
            "noUsageRecords": int(aggregate[7] or 0),
            "agentTestRecords": int(aggregate[8] or 0),
            "businessRecords": int(aggregate[9] or 0),
        },
    }


@router.post("/video-billing/reconcile")
async def video_billing_reconcile(request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("mv:video:billing-reconcile", 0))))
    else:
        # SQLite reserves the writer for this transaction even when the UPDATE matches no rows.
        await db.execute(update(GenerationJobModel).where(false()).values(status=GenerationJobModel.status))
    active = (
        await db.execute(
            select(GenerationJobModel.id, GenerationJobModel.status)
            .where(
                GenerationJobModel.kind == "billing_reconcile",
                GenerationJobModel.status.in_(("queued", "running")),
                GenerationJobModel.deleted_at.is_(None),
            )
            .order_by(GenerationJobModel.created_at.desc())
            .limit(1)
        )
    ).one_or_none()
    if active:
        await db.commit()
        return {"jobId": active.id, "status": active.status, "reused": True}
    job = await job_manager.enqueue(
        db,
        "billing_reconcile",
        {"_provider": "internal", "requestedBy": user.id},
        user_id=user.id,
    )
    await audit(db, request, user, "video_billing.reconcile", "video_billing", after={"jobId": job.id})
    await db.commit()
    await job_manager.dispatch(job, run_video_billing_reconciliation)
    return {"jobId": job.id, "status": job.status, "reused": False}


async def _billing_reference_url_map(db: AsyncSession, urls: set[str]) -> dict[str, str]:
    """把供应商 asset:// 引用反查为可在管理后台预览的 TOS 原图。

    历史对账不能受人物软删除影响，因此这里刻意不筛 deleted_at；原始 asset://
    仍由详情响应的 providerUrl 返回，避免丢失供应商侧审计依据。
    """
    asset_urls = {url for url in urls if url.startswith("asset://")}
    if not asset_urls:
        return {}
    humans = (
        (
            await db.execute(
                select(DigitalHumanModel)
                .where(DigitalHumanModel.asset_avatar_url.in_(asset_urls))
                .order_by(DigitalHumanModel.deleted_at.is_(None).desc(), DigitalHumanModel.updated_at.desc())
            )
        )
        .scalars()
        .all()
    )
    resolved: dict[str, str] = {}
    for human in humans:
        preview_url = str(human.avatar_url or human.avatar_thumbnail_url or "")
        asset_url = str(human.asset_avatar_url or "")
        if asset_url and preview_url and asset_url not in resolved:
            resolved[asset_url] = preview_url
    return resolved


@router.get("/video-billing/{record_id}")
async def video_billing_detail(record_id: str, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_super_admin(user)
    row = (
        await db.execute(
            select(VideoBillingRecordModel, GenerationJobModel)
            .join(GenerationJobModel, GenerationJobModel.id == VideoBillingRecordModel.generation_job_id)
            .where(VideoBillingRecordModel.id == record_id, VideoBillingRecordModel.deleted_at.is_(None))
        )
    ).one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="对账记录不存在")
    record, job = row
    request_data = job.request or {}
    result_data = job.result or {}
    bindings = request_data.get("_referenceBindings") if isinstance(request_data.get("_referenceBindings"), dict) else {}
    raw_references = []
    seen: set[str] = set()
    for kind, key in (("图片", "image_urls"), ("视频", "video_urls"), ("音频", "audio_urls")):
        for url in request_data.get(key) or []:
            if isinstance(url, str) and url not in seen:
                seen.add(url)
                raw_references.append({"label": f"{kind} {len(raw_references) + 1}", "type": kind, "url": url})
    for label, value in bindings.items():
        url = value.get("url") if isinstance(value, dict) else None
        if isinstance(url, str) and url not in seen:
            seen.add(url)
            raw_references.append({"label": label, "type": str(value.get("type") or "参考"), "url": url})
    resolved_urls = await _billing_reference_url_map(db, seen)
    references = []
    for reference in raw_references:
        provider_url = reference["url"]
        preview_url = resolved_urls.get(provider_url, provider_url)
        references.append(
            {
                **reference,
                "url": preview_url,
                **({"providerUrl": provider_url} if preview_url != provider_url else {}),
            }
        )
    prompts = []
    for label, key in (
        ("最终提交提示词", "prompt"),
        ("合规重试提示词", "_contentSafetyRetryPrompt"),
        ("供应商编译提示词", "_compiledPrompt"),
        ("原始业务提示词", "_sourcePrompt"),
    ):
        value = request_data.get(key)
        if isinstance(value, str) and value.strip() and value not in {item["content"] for item in prompts}:
            prompts.append({"label": label, "content": value})
    return {
        "id": record.id,
        "generationJobId": job.id,
        "generationOrigin": job.generation_origin,
        "agentName": job.agent_name,
        "agentRunId": job.agent_run_id,
        "testRunId": job.test_run_id,
        "providerTaskId": job.provider_task_id,
        "status": job.status,
        "error": job.error or "",
        "model": record.model,
        "provider": record.provider,
        "resolution": record.resolution,
        "providerResolution": str(result_data.get("providerResolution") or ""),
        "actualWidth": result_data.get("actualWidth"),
        "actualHeight": result_data.get("actualHeight"),
        "fps": result_data.get("fps"),
        "codec": str(result_data.get("codec") or ""),
        "actualDuration": result_data.get("actualDuration"),
        "fileSize": result_data.get("fileSize"),
        "durationSeconds": _money(result_data.get("duration") or request_data.get("duration")),
        "generationElapsedSeconds": generation_elapsed_seconds(
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        ),
        "usageQuantity": _money(record.usage_quantity),
        "usageUnit": record.usage_unit,
        **_video_rate_json(record),
        "amount": _money(record.amount),
        "billingStatus": record.billing_status,
        "attempt": job.attempt,
        "providerAttempts": request_data.get("_providerAttempts") or [],
        "providerRequest": request_data.get("_providerRequest"),
        "requestedChannel": request_data.get("channel"),
        "routingMode": ("specified" if request_data.get("channel") else "automatic") if "channel" in request_data else "unknown",
        "prompts": prompts,
        "references": references,
        "rawUsage": record.raw_usage,
        "result": {key: result_data.get(key) for key in ("videoUrl", "coverUrl", "duration", "ratio") if result_data.get(key) is not None},
    }
