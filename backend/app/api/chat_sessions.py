from __future__ import annotations

import asyncio
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_attribution import require_generation_attribution
from app.api.events import sse
from app.auth import CurrentUser, stream_session_active
from app.chat import ChatSessionNotFound, chat_manager
from app.database import database_session
from app.prompts import get_prompt
from app.schemas import ChatMessageCreate, ChatSessionCreate

router = APIRouter()


@router.get("/api/chat/sessions")
async def list_chat_sessions(user: CurrentUser, limit: Annotated[int | None, Query(ge=1, le=200)] = None, before: Annotated[str | None, Query(max_length=80)] = None) -> list[dict]:
    return await chat_manager.list(user.id, limit=limit, before=before)


@router.post("/api/chat/sessions", status_code=201)
async def create_chat_session(payload: ChatSessionCreate, user: CurrentUser) -> dict:
    system_prompt = payload.system_prompt.strip() or (await get_prompt("chat.default_system")).render()
    return (await chat_manager.create(user.id, system_prompt)).summary()


@router.get("/api/chat/{session_id}")
async def get_chat_session(session_id: str, user: CurrentUser, limit: Annotated[int | None, Query(ge=1, le=200)] = None, before: Annotated[int | None, Query(ge=1)] = None) -> dict:
    item = await chat_manager.history(user.id, session_id, limit=limit, before=before)
    if item is None:
        raise HTTPException(404, "对话不存在")
    return item


@router.post("/api/chat/{session_id}/messages", status_code=202, dependencies=[Depends(require_generation_attribution)])
async def post_chat_message(session_id: str, payload: ChatMessageCreate, user: CurrentUser) -> dict:
    try:
        last_seq = await chat_manager.post(user.id, session_id, payload.text.strip())
    except ChatSessionNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, "lastSeq": last_seq}


@router.post("/api/chat/{session_id}/interrupt")
async def interrupt_chat(session_id: str, user: CurrentUser) -> dict:
    if not await chat_manager.exists(user.id, session_id):
        raise HTTPException(404, "对话不存在")
    await chat_manager.interrupt(session_id)
    return {"ok": True}


@router.delete("/api/chat/{session_id}")
async def delete_chat(session_id: str, user: CurrentUser) -> dict:
    if not await chat_manager.delete(user.id, session_id):
        raise HTTPException(404, "对话不存在")
    return {"ok": True}


@router.get("/api/chat/{session_id}/events")
async def chat_events(session_id: str, request: Request, user: CurrentUser, after: int = 0, db: AsyncSession = Depends(database_session)) -> StreamingResponse:
    await db.close()
    session = await chat_manager.summary(user.id, session_id)
    if session is None:
        raise HTTPException(404, "对话不存在")

    async def stream():
        cursor = after
        yield sse({"type": "hello", "session": session})
        while not await request.is_disconnected() and await stream_session_active(request, user.id):
            fresh = await chat_manager.events_after(user.id, session_id, cursor)
            if fresh is None:
                return
            if fresh:
                for event in fresh:
                    cursor = event["seq"]
                    yield sse({"type": "event", "event": event})
            else:
                yield sse({"type": "heartbeat", "ts": time.time()})
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
