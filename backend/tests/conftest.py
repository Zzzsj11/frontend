from __future__ import annotations

import asyncio
import ipaddress
import os
import shutil
import socket
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest

TEST_DB_DIR = Path(tempfile.mkdtemp(prefix="mv-agent-backend-test-"))
TEST_DB = TEST_DB_DIR / "database.sqlite3"
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{TEST_DB}"
os.environ["REDIS_URL"] = "fakeredis://"
# Unit tests must never inherit paid text credentials or a routing channel from .env.
os.environ["LLM_CHANNEL"] = ""
os.environ["LLM_API_KEY"] = "test-only-llm-key"
os.environ["ALL_IN_ONE_API_KEY"] = "test-only-all-in-one-key"
os.environ["AIGC_TOKEN"] = "test-only-shared-provider-key"
os.environ["GENERAL_OUTLINE_LLM_MODEL"] = ""
os.environ["VIDEO_MODEL"] = "doubao-seedance-2.0-all-in-one"


def _local_test_address(sock, address):
    if sock.family == socket.AF_UNIX:
        return address
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        raise AssertionError(f"External socket family disabled in unit tests: {sock.family}")
    host, *rest = address
    if host == "localhost":
        host = "127.0.0.1" if sock.family == socket.AF_INET else "::1"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is None or not (ip.is_loopback or (getattr(ip, "ipv4_mapped", None) and ip.ipv4_mapped.is_loopback)):
        raise AssertionError(f"External network disabled in unit tests: {host}")
    return (str(ip), *rest)


@pytest.fixture(scope="session", autouse=True)
def offline_network():
    """Enforce the unit-test boundary below HTTP clients, provider SDKs and test transports."""
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex
    sendto = socket.socket.sendto
    sendmsg = getattr(socket.socket, "sendmsg", None)

    def local_connect(sock, address):
        return connect(sock, _local_test_address(sock, address))

    def local_connect_ex(sock, address):
        return connect_ex(sock, _local_test_address(sock, address))

    def local_sendto(sock, data, *args):
        return sendto(sock, data, *args[:-1], _local_test_address(sock, args[-1]))

    def local_sendmsg(sock, buffers, ancdata=(), flags=0, address=None):
        if address is None:
            return sendmsg(sock, buffers, ancdata, flags)
        return sendmsg(sock, buffers, ancdata, flags, _local_test_address(sock, address))

    send_http = httpx.HTTPTransport.handle_request
    send_async_http = httpx.AsyncHTTPTransport.handle_async_request

    def require_loopback_url(request):
        host = request.url.host
        if host == "localhost":
            return
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is None or not (ip.is_loopback or (getattr(ip, "ipv4_mapped", None) and ip.ipv4_mapped.is_loopback)):
            raise AssertionError(f"External HTTP disabled in unit tests: {host}")

    def local_http(transport, request):
        require_loopback_url(request)
        return send_http(transport, request)

    async def local_async_http(transport, request):
        require_loopback_url(request)
        return await send_async_http(transport, request)

    with pytest.MonkeyPatch.context() as m:
        for variable in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            m.delenv(variable, raising=False)
        m.setenv("NO_PROXY", "*")
        m.setenv("no_proxy", "*")
        m.setattr(httpx.HTTPTransport, "handle_request", local_http)
        m.setattr(httpx.AsyncHTTPTransport, "handle_async_request", local_async_http)
        m.setattr(socket.socket, "connect", local_connect)
        m.setattr(socket.socket, "connect_ex", local_connect_ex)
        m.setattr(socket.socket, "sendto", local_sendto)
        if sendmsg:
            m.setattr(socket.socket, "sendmsg", local_sendmsg)
        yield


@pytest.fixture(scope="session")
def authenticated_session():
    import dataclasses

    from fastapi.testclient import TestClient

    from app.auth import hash_password
    from app.database import engine, session_factory
    from app.models import AdminRoleModel, Base, UserAdminRoleModel, UserModel

    async def create_test_schema() -> None:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        # Explicit fixture-only identity; the application never creates default users.
        async with session_factory() as db:
            admin = UserModel(id=f"user-{uuid4().hex}", username="admin", password_hash=hash_password("123456"), role="admin", must_change_password=True)
            db.add(admin)
            db.add(AdminRoleModel(id="admin-role-super", code="super_admin", name="超级管理员", description="测试角色"))
            await db.flush()
            db.add(UserAdminRoleModel(id=f"uar-super-{admin.id}", user_id=admin.id, role_id="admin-role-super"))
            await db.commit()

    # SQLite is an isolated test database; deployed databases remain Alembic-only.
    asyncio.run(create_test_schema())
    from app import main, model_access

    model_access.settings = dataclasses.replace(model_access.settings, toapis_api_key="test-only-toapis-key")
    app = main.app

    # Unit tests explicitly claim synthetic jobs. A background scheduler would race
    # those assertions and could poll fixture IDs after their provider doubles expire.
    with patch("app.video_reconciliation.serve", new=asyncio.Event().wait), patch("app.custom_storyboard.serve", new=asyncio.Event().wait), TestClient(app) as test_client:
        # 统一打上测试批次头，每次全量测试的 API 耗时自动入库（管理后台「接口耗时」可见）
        run_id = f"pytest-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid4().hex[:12]}"
        test_client.headers.update({"X-Test-Run-Id": run_id, "X-Agent-Name": "code-agent", "X-Agent-Run-Id": run_id})
        login = test_client.post("/api/auth/login", json={"username": "admin", "password": "123456"})
        assert login.status_code == 200
        test_client.headers["Authorization"] = f"Bearer {login.json()['accessToken']}"
        changed = test_client.post(
            "/api/auth/change-password",
            json={"current_password": "123456", "new_password": "secure-admin-123"},
        )
        assert changed.status_code == 200
        test_client.headers["Authorization"] = f"Bearer {changed.json()['accessToken']}"
        # Snapshot the seeded database before any test can enqueue work.
        with sqlite3.connect(TEST_DB) as seeded, sqlite3.connect(TEST_DB_DIR / "seeded.sqlite3") as template:
            seeded.backup(template)
        yield test_client, test_client.headers["Authorization"]
    shutil.rmtree(TEST_DB_DIR, ignore_errors=True)


@pytest.fixture(scope="session")
def client(authenticated_session):
    return authenticated_session[0]


@pytest.fixture
async def isolated_jobs_db(authenticated_session, tmp_path, monkeypatch):
    """Run whole-queue recovery and saturation cases against their own seeded SQLite copy."""
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.database import session_factory

    path = tmp_path / "isolated-jobs.sqlite3"
    shutil.copyfile(TEST_DB_DIR / "seeded.sqlite3", path)
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    with monkeypatch.context() as patcher:
        client, original_authorization = authenticated_session
        patcher.setitem(client.headers, "Authorization", original_authorization)
        patcher.setitem(session_factory.kw, "bind", engine)
        try:
            yield path
        finally:
            await engine.dispose()
