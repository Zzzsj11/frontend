from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import case, select, tuple_, update
from sqlalchemy.orm import selectinload

from .config import settings
from .database import session_factory
from .error_logging import redact_error_text
from .generation_context import AsyncOpenAI
from .jobs import Job, jobs
from .llm_failover import choose_model, record_failure, record_success
from .llm_policy import LlmContentPolicyError, check_provider_text, completion_options
from .models import ChatMessageModel, ChatSessionModel, utcnow
from .redis_store import append_chat_event, chat_events_after, redis
from .token_usage import add_token_usage
from .usage_quota import consume_daily_quota


class ChatSessionNotFound(LookupError):
    pass


@dataclass
class ChatSession:
    id: str
    user_id: str
    system_prompt: str
    title: str
    status: str
    created_at: float
    messages: list[dict[str, str]] = field(default_factory=list)
    last_seq: int = 0

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "createdAt": self.created_at,
            "lastSeq": self.last_seq,
        }


class ChatManager:
    def __init__(self) -> None:
        self.tasks: dict[str, asyncio.Task] = {}

    @staticmethod
    def _from_model(model: ChatSessionModel) -> ChatSession:
        messages = [{"role": item.role, "content": item.content} for item in model.messages]
        return ChatSession(
            id=model.id,
            user_id=model.user_id or "",
            system_prompt=model.system_prompt,
            title=model.title,
            status=model.status,
            created_at=model.created_at.timestamp(),
            messages=messages,
        )

    async def create(self, user_id: str, system_prompt: str) -> ChatSession:
        model = ChatSessionModel(id=f"chat-{uuid.uuid4().hex}", user_id=user_id, system_prompt=system_prompt)
        async with session_factory() as session:
            session.add(model)
            await session.commit()
            await session.refresh(model)
        return ChatSession(
            id=model.id,
            user_id=user_id,
            system_prompt=model.system_prompt,
            title=model.title,
            status=model.status,
            created_at=model.created_at.timestamp(),
            messages=[],
        )

    @staticmethod
    def _summaries(user_id: str):
        model = ChatSessionModel
        return select(model.id, model.title, model.status, model.created_at).where(model.user_id == user_id, model.deleted_at.is_(None))

    @staticmethod
    def _summary(row, seq) -> dict:
        return {"id": row.id, "title": row.title, "status": row.status, "createdAt": row.created_at.timestamp(), "lastSeq": int(seq or 0)}

    async def summary(self, user_id: str, session_id: str) -> dict | None:
        async with session_factory() as db:
            row = (await db.execute(self._summaries(user_id).where(ChatSessionModel.id == session_id))).one_or_none()
        return self._summary(row, await redis.get(f"chat:{session_id}:seq")) if row else None

    async def list(self, user_id: str, *, limit: int | None = None, before: str | None = None) -> list[dict]:
        model = ChatSessionModel
        query = self._summaries(user_id).order_by(model.created_at.desc(), model.id.desc())
        if before:
            anchor = select(model.created_at, model.id).where(model.id == before, model.user_id == user_id).scalar_subquery()
            query = query.where(tuple_(model.created_at, model.id) < anchor)
        if limit is not None:
            query = query.limit(limit)
        async with session_factory() as db:
            rows = (await db.execute(query)).all()
        sequences = await redis.mget([f"chat:{row.id}:seq" for row in rows]) if rows else []
        return [self._summary(row, seq) for row, seq in zip(rows, sequences, strict=True)]

    async def history(self, user_id: str, session_id: str, *, limit: int | None, before: int | None) -> dict | None:
        async with session_factory() as db:
            row = (await db.execute(self._summaries(user_id).where(ChatSessionModel.id == session_id))).one_or_none()
            if row is None:
                return None
            message = ChatMessageModel
            query = select(message.id, message.role, message.content).where(message.session_id == session_id, message.deleted_at.is_(None))
            if before is not None:
                query = query.where(message.id < before)
            if limit is not None:
                newest = (await db.execute(query.order_by(message.id.desc()).limit(limit + 1))).all()
                messages = list(reversed(newest[:limit]))
                page = {"nextBeforeId": messages[0].id if len(newest) > limit else None}
            else:
                messages = (await db.execute(query.order_by(message.id))).all()
                page = {}
        summary = self._summary(row, await redis.get(f"chat:{session_id}:seq"))
        return {**summary, **page, "messages": [{"role": m.role, "content": m.content} for m in messages]}

    async def exists(self, user_id: str, session_id: str) -> bool:
        async with session_factory() as db:
            return bool(
                await db.scalar(select(ChatSessionModel.id).where(ChatSessionModel.id == session_id, ChatSessionModel.user_id == user_id, ChatSessionModel.deleted_at.is_(None)))
            )

    async def delete(self, user_id: str, session_id: str) -> bool:
        async with session_factory() as session:
            model = await session.get(ChatSessionModel, session_id)
            if not model or model.user_id != user_id or model.deleted_at is not None:
                return False
            model.deleted_at = utcnow()
            await session.execute(
                update(ChatMessageModel).where(ChatMessageModel.session_id == session_id, ChatMessageModel.deleted_at.is_(None)).values(deleted_at=model.deleted_at)
            )
            await session.commit()
        await self.interrupt(session_id)
        await redis.delete(f"chat:{session_id}:seq", f"chat:{session_id}:events")
        return True

    async def post(self, user_id: str, session_id: str, text: str) -> int:
        if not text.strip():
            if not await self.exists(user_id, session_id):
                raise ChatSessionNotFound("对话不存在")
            raise ValueError("聊天消息不能为空")
        async with session_factory() as db:
            has_messages = select(ChatMessageModel.id).where(ChatMessageModel.session_id == session_id, ChatMessageModel.deleted_at.is_(None)).exists()
            claimed = await db.scalar(
                update(ChatSessionModel)
                .where(ChatSessionModel.id == session_id, ChatSessionModel.user_id == user_id, ChatSessionModel.deleted_at.is_(None), ChatSessionModel.status != "running")
                .values(status="running", title=case((has_messages, ChatSessionModel.title), else_=text.splitlines()[0][:60]))
                .returning(ChatSessionModel.id)
            )
            if not claimed:
                if not await db.scalar(
                    select(ChatSessionModel.id).where(ChatSessionModel.id == session_id, ChatSessionModel.user_id == user_id, ChatSessionModel.deleted_at.is_(None))
                ):
                    raise ChatSessionNotFound("对话不存在")
                raise RuntimeError("助手仍在回复或对话已删除")
            await consume_daily_quota(db, user_id=user_id, category="chat", commit=False)
            db.add(ChatMessageModel(session_id=session_id, role="user", content=text))
            job = await jobs.enqueue(db, "chat", {"session_id": session_id}, user_id=user_id)
            last_seq = int(await redis.get(f"chat:{session_id}:seq") or 0)
            # Clear the previous cancellation before publishing the new job.
            await redis.delete(f"chat:{session_id}:cancel")
            await db.commit()
        try:
            event = await append_chat_event(session_id, "user", {"text": text})
            await append_chat_event(session_id, "state", {"status": "running"})
        except Exception:
            # PostgreSQL holds the message and job, even when notifications fail.
            event = {"seq": last_seq}
        await jobs.dispatch(job, lambda item: self.run_persisted(session_id, item))
        return event["seq"]

    async def run_persisted(self, session_id: str, _job: Job | None = None) -> dict[str, str]:
        async with session_factory() as db:
            result = await db.execute(
                select(ChatSessionModel)
                .where(ChatSessionModel.id == session_id, ChatSessionModel.deleted_at.is_(None))
                .options(selectinload(ChatSessionModel.messages.and_(ChatMessageModel.deleted_at.is_(None))))
            )
            model = result.scalar_one_or_none()
        if not model:
            raise RuntimeError("对话不存在")
        await self._run(self._from_model(model), propagate=True)
        return {"sessionId": session_id}

    async def _run(self, session: ChatSession, *, propagate: bool = False) -> None:
        usage: Any = {}
        request_id: str | None = None
        usage_recorded = False
        openai_client = None
        text_scope = None
        model_used = settings.llm_model
        provider_started = provider_completed = False
        try:
            if not settings.llm_api_key:
                raise RuntimeError("LLM_API_KEY 未配置")
            chunks: list[str] = []
            if settings.llm_api_mode == "anthropic":
                async with httpx.AsyncClient(timeout=120) as client:
                    response = await client.post(
                        f"{settings.llm_base_url.rstrip('/')}/v1/messages",
                        headers={
                            "x-api-key": settings.llm_api_key,
                            "anthropic-version": "2023-06-01",
                            "content-type": "application/json",
                        },
                        json={
                            "model": settings.llm_model,
                            "system": session.system_prompt,
                            "messages": session.messages,
                            "max_tokens": 2048,
                        },
                    )
                    response.raise_for_status()
                    body = response.json()
                    usage = body.get("usage") or {}
                    request_id = body.get("id")
                text = "".join(block.get("text", "") for block in body.get("content", []) if block.get("type") == "text")
                if text:
                    chunks.append(text)
                    await append_chat_event(session.id, "assistant_delta", {"text": text})
            else:
                if settings.llm_model.endswith("-all-in-one"):
                    from .all_in_one import chat_client, upstream_model

                    client = chat_client(user_id=session.user_id)
                    model_used = await choose_model(settings.llm_model)
                    model = upstream_model(model_used)
                    options = completion_options(model, 2048)
                else:
                    client = AsyncOpenAI(api_key=settings.llm_api_key, base_url=settings.llm_base_url)
                    model = await choose_model(settings.llm_model)
                    options = completion_options(model, 2048) if settings.llm_channel in {"yseeai", "toapis"} else {}
                    model_used = model
                openai_client = client
                provider_started = True
                payload = dict(
                    model=model, **options, messages=[{"role": "system", "content": session.system_prompt}, *session.messages], stream=True, stream_options={"include_usage": True}
                )
                if settings.llm_model.endswith("-all-in-one"):
                    from .generation_context import current_job_id
                    from .text_admission import text_slot
                    from .text_recovery import create_stream, platform_job_id

                    scope = text_slot()
                    await scope.__aenter__()
                    text_scope = scope

                    async def on_retry(exc):
                        async with session_factory() as db:
                            add_token_usage(
                                db,
                                operation="chat_retry",
                                provider="all-in-one",
                                model=model_used,
                                usage={**getattr(exc, "platform_usage", {}), "submissionRejected": True},
                                user_id=session.user_id,
                                chat_session_id=session.id,
                                request_id=platform_job_id(exc),
                            )
                            await db.commit()

                    stream = await create_stream(client, payload, key=f"mv-chat-{current_job_id() or uuid.uuid4().hex}", on_retry=on_retry)
                else:
                    stream = await client.chat.completions.create(**payload)
                async for chunk in stream:
                    if await redis.get(f"chat:{session.id}:cancel"):
                        raise asyncio.CancelledError
                    if chunk.usage:
                        usage = chunk.usage
                    request_id = request_id or getattr(chunk, "id", None)
                    text = chunk.choices[0].delta.content if chunk.choices else None
                    if text:
                        chunks.append(text)
                        await append_chat_event(session.id, "assistant_delta", {"text": text})
                check_provider_text("".join(chunks))
                provider_completed = True
                await record_success(model_used)
            answer = "".join(chunks)
            async with session_factory() as db:
                db.add(ChatMessageModel(session_id=session.id, role="assistant", content=answer))
                _, normalized_usage = add_token_usage(
                    db,
                    operation="chat",
                    provider="all-in-one" if settings.llm_model.endswith("-all-in-one") else (settings.llm_channel or settings.llm_api_mode),
                    model=model_used,
                    usage=usage,
                    user_id=session.user_id,
                    chat_session_id=session.id,
                    request_id=request_id,
                )
                await db.commit()
                usage_recorded = True
            await append_chat_event(session.id, "assistant_done", {"text": answer, "usage": normalized_usage})
        except asyncio.CancelledError:
            if not usage_recorded:
                async with session_factory() as db:
                    add_token_usage(
                        db,
                        operation="chat_cancelled",
                        provider="all-in-one" if settings.llm_model.endswith("-all-in-one") else (settings.llm_channel or settings.llm_api_mode),
                        model=model_used,
                        usage=usage,
                        user_id=session.user_id,
                        chat_session_id=session.id,
                        request_id=request_id,
                    )
                    await db.commit()
            await append_chat_event(session.id, "interrupted", {})
            if propagate:
                raise
        except Exception as exc:
            usage = getattr(exc, "platform_usage", usage)
            request_id = getattr(exc, "platform_job_id", request_id)
            if provider_started and not provider_completed and not isinstance(exc, LlmContentPolicyError):
                await record_failure(model_used)
            if not usage_recorded:
                async with session_factory() as db:
                    add_token_usage(
                        db,
                        operation="chat_failed",
                        provider="all-in-one" if settings.llm_model.endswith("-all-in-one") else (settings.llm_channel or settings.llm_api_mode),
                        model=model_used,
                        usage=usage,
                        user_id=session.user_id,
                        chat_session_id=session.id,
                        request_id=request_id,
                    )
                    await db.commit()
            await append_chat_event(session.id, "error", {"text": redact_error_text(str(exc))})
            if propagate:
                exc.usage_recorded = True
                raise
        finally:
            if text_scope is not None:
                await text_scope.__aexit__(None, None, None)
            if openai_client is not None:
                await openai_client.close()
            async with session_factory() as db:
                model = await db.get(ChatSessionModel, session.id)
                if model:
                    model.status = "idle"
                    await db.commit()
            await append_chat_event(session.id, "state", {"status": "idle"})

    async def interrupt(self, session_id: str) -> None:
        await redis.set(f"chat:{session_id}:cancel", "1", ex=300)
        task = self.tasks.get(session_id)
        if task and not task.done():
            task.cancel()

    async def events_after(self, user_id: str, session_id: str, after: int) -> list[dict[str, Any]] | None:
        if not await self.exists(user_id, session_id):
            return None
        return await chat_events_after(session_id, after)


chat_manager = ChatManager()
