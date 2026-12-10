from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.database import database_session
from app.models import TokenUsageModel
from app.project_access import owned_task

router = APIRouter(prefix="/api")


@router.get("/token-usage")
async def list_token_usage(user: CurrentUser, project_task_id: str | None = None, db: AsyncSession = Depends(database_session), offset: int = 0, limit: int = 100) -> dict:
    filters = [TokenUsageModel.user_id == user.id, TokenUsageModel.deleted_at.is_(None)]
    if project_task_id:
        await owned_task(db, user.id, project_task_id)
        filters.append(TokenUsageModel.project_task_id == project_task_id)
    totals = (
        await db.execute(
            select(
                func.sum(TokenUsageModel.input_tokens),
                func.sum(TokenUsageModel.output_tokens),
                func.sum(TokenUsageModel.cached_input_tokens),
                func.sum(TokenUsageModel.total_tokens),
                func.count(),
            ).where(*filters)
        )
    ).one()
    query = select(TokenUsageModel).where(*filters).order_by(TokenUsageModel.created_at, TokenUsageModel.id).offset(max(0, offset)).limit(max(1, min(limit, 500)))
    items = (await db.scalars(query)).all()
    return {
        "summary": dict(zip(("inputTokens", "outputTokens", "cachedInputTokens", "totalTokens", "calls"), (int(value or 0) for value in totals))),
        "records": [
            {
                "id": item.id,
                "operation": item.operation,
                "provider": item.provider,
                "model": item.model,
                "requestId": item.request_id,
                "projectId": item.project_id,
                "projectTaskId": item.project_task_id,
                "storyboardLineId": item.storyboard_line_id,
                "generationJobId": item.generation_job_id,
                "chatSessionId": item.chat_session_id,
                "inputTokens": item.input_tokens,
                "outputTokens": item.output_tokens,
                "cachedInputTokens": item.cached_input_tokens,
                "totalTokens": item.total_tokens,
                "createdAt": item.created_at.isoformat(),
            }
            for item in items
        ],
    }
