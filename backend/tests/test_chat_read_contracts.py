from unittest.mock import AsyncMock

from sqlalchemy import insert
from test_multi_user import create_and_login_user

from app import chat
from app.database import session_factory
from app.models import ChatMessageModel, utcnow


def test_chat_pages_retain_order_and_use_one_event_cursor_read(client, monkeypatch):
    import asyncio

    _, owner = create_and_login_user(client, "chat-pages-owner")
    _, other = create_and_login_user(client, "chat-pages-other")
    ids = [client.post("/api/chat/sessions", json={"system_prompt": "private"}, headers=owner).json()["id"] for _ in range(3)]
    cursors = AsyncMock(side_effect=lambda keys: [None] * len(keys))
    monkeypatch.setattr(chat.redis, "mget", cursors)
    page = client.get("/api/chat/sessions", params={"limit": 2}, headers=owner).json()
    assert [row["id"] for row in page] == ids[::-1][:2]
    cursors.assert_awaited_once()
    assert all("system_prompt" not in row and row["lastSeq"] == 0 for row in page)
    assert [row["id"] for row in client.get("/api/chat/sessions", params={"before": page[-1]["id"]}, headers=owner).json()] == ids[:1]
    path = f"/api/chat/{ids[0]}"

    async def seed():
        async with session_factory.begin() as db:
            for n in range(5):
                await db.execute(insert(ChatMessageModel).values(session_id=ids[0], content=str(n), role="user", deleted_at=utcnow() if n == 3 else None))

    asyncio.run(seed())
    latest = client.get(path, params={"limit": 2}, headers=owner).json()
    assert [row["content"] for row in latest["messages"]] == ["2", "4"]
    older = client.get(path, params={"limit": 2, "before": latest["nextBeforeId"]}, headers=owner).json()
    assert [row["content"] for row in older["messages"]] == ["0", "1"]
    assert older["nextBeforeId"] is None
    assert client.get(path, params={"limit": 2}, headers=other).status_code == 404
    assert client.post(path + "/interrupt", headers=other).status_code == 404


async def test_chat_stream_finishes_when_its_session_is_deleted(client, monkeypatch):
    from types import SimpleNamespace

    from app.api import chat_sessions

    owner = client.get("/api/auth/me").json()["id"]
    sid = client.post("/api/chat/sessions", json={}).json()["id"]
    monkeypatch.setattr(chat_sessions, "stream_session_active", AsyncMock(return_value=True))
    response = await chat_sessions.chat_events(sid, SimpleNamespace(is_disconnected=AsyncMock(return_value=False)), SimpleNamespace(id=owner), db=AsyncMock())
    stream = response.body_iterator
    assert '"hello"' in await anext(stream)
    assert client.delete(f"/api/chat/{sid}").status_code == 200
    assert await anext(stream, None) is None
