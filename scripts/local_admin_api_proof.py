"""Concurrency checks for admin endpoints against the migrated disposable PostgreSQL instance."""

import asyncio
from unittest.mock import AsyncMock, patch

import httpx


async def assert_single_billing_reconciliation(
    app, sessions, observer, batch_headers, password
):
    from app.auth import hash_password
    from app.jobs import jobs
    from app.models import UserAdminRoleModel, UserModel
    from app.seeding.access import seed_access

    admins = ("reconcile-admin-a", "reconcile-admin-b")
    async with sessions.begin() as db:
        await seed_access(db)
        for username in admins:
            db.add(
                UserModel(
                    id=username,
                    username=username,
                    password_hash=hash_password(password),
                    role="admin",
                )
            )
            await db.flush()
            db.add(
                UserAdminRoleModel(
                    id="role-" + username, user_id=username, role_id="admin-role-super"
                )
            )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://local",
        headers=batch_headers,
    ) as client:
        auth = []
        for username in admins:
            response = await client.post(
                "/api/auth/login", json={"username": username, "password": password}
            )
            assert response.status_code == 200
            auth.append({"Authorization": "Bearer " + response.json()["accessToken"]})
        path = "/api/admin/video-billing/reconcile"
        with patch.object(jobs, "dispatch", new_callable=AsyncMock) as dispatch:
            # Both real handlers must be waiting before either can inspect the queue.
            lock_name = "mv:video:billing-reconcile"
            await observer.execute(
                "SELECT pg_advisory_lock(hashtextextended($1, 0))", lock_name
            )
            waiting = [
                asyncio.create_task(client.post(path, headers=headers))
                for headers in auth
            ]
            try:
                async with asyncio.timeout(6):
                    while (
                        await observer.fetchval(
                            "SELECT count(*) FROM pg_locks WHERE database=(SELECT oid FROM pg_database WHERE datname=current_database()) AND locktype='advisory' AND NOT granted"
                        )
                    ) != 2:
                        await asyncio.sleep(0.02)
            finally:
                await observer.execute(
                    "SELECT pg_advisory_unlock(hashtextextended($1, 0))", lock_name
                )
                responses = await asyncio.gather(*waiting)
            assert all(r.status_code == 200 for r in responses)
            first, second = (r.json() for r in responses)
            assert first["jobId"] == second["jobId"] and {
                first["reused"],
                second["reused"],
            } == {False, True}
            assert dispatch.await_count == 1
            count = (
                "SELECT count(*) FROM generation_jobs WHERE kind='billing_reconcile'"
            )
            assert await observer.fetchval(count) == 1
            await observer.execute(
                "UPDATE generation_jobs SET status='succeeded' WHERE id=$1",
                first["jobId"],
            )
            retry = await client.post(path, headers=auth[1])
            assert (
                retry.status_code == 200
                and retry.json()["reused"] is False
                and retry.json()["jobId"] != first["jobId"]
            )
            assert dispatch.await_count == 2 and await observer.fetchval(count) == 2
        return {**batch_headers, **auth[0]}


async def assert_comparisons_release_pool(app, headers):
    from app.admin_routes import comparisons

    waiting = asyncio.Queue()
    release = asyncio.Event()

    async def hold_model(**kwargs):
        await waiting.put(True)
        await release.wait()
        return []

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local", headers=headers
    ) as client:
        with (
            patch.object(comparisons, "compare_chat_models", hold_model),
            patch.object(comparisons, "compare_general_outlines", hold_model),
        ):
            model = "gpt-6.1-sol-all-in-one"
            held = [
                asyncio.create_task(
                    client.post(
                        "/api/admin/chat-comparison/run",
                        json={"models": [model], "prompt": "synthetic"},
                    )
                ),
                asyncio.create_task(
                    client.post(
                        "/api/admin/chat-comparison/general-outline",
                        json={
                            "models": [model],
                            "genre": "synthetic",
                            "empty_shot_count": 1,
                            "character_shot_count": 0,
                            "total_duration": 1,
                        },
                    )
                ),
            ]
            try:
                async with asyncio.timeout(8):
                    for _ in held:
                        await waiting.get()
                    assert (await client.get("/api/auth/me")).status_code == 200
            finally:
                release.set()
                results = await asyncio.gather(*held)
            assert all(response.status_code == 200 for response in results)
