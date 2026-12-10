from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import event, insert, select
from starlette.requests import Request

from app.admin_routes import comparisons
from app.database import session_factory
from app.models import ServerMetricSampleModel, UserModel
from app.monitoring_history import MAX_POINTS
from app.rbac import attach_admin_access
from app.server_monitoring import monitoring_summary


@contextmanager
def capture_queries(db):
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", capture)


async def test_monitoring_limits_history_preserves_chart_peaks_and_full_latest(isolated_jobs_db):
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=34)
    async with session_factory() as db:
        await db.execute(
            insert(ServerMetricSampleModel),
            [
                {
                    "id": f"metric-{i:04}",
                    "source": "history-proof",
                    "captured_at": start + (end - start) * i / 598,
                    "cpu_percent": 99 if i == 89 else 2,
                    "network_rx_bps": 888888 if i == 102 else 4,
                    "memory_total_bytes": 10,
                    "memory_available_bytes": 1 if i == 102 else 9,
                    "containers": [{"trace": "x" * 1024}],
                    "workloads": {"trace": "x" * 1024},
                }
                for i in range(599)
            ],
        )
        await db.commit()
        with capture_queries(db) as reads:
            summary = await monitoring_summary(db, 35 * 24, source="history-proof", compact=True)
        points = summary["points"]
        assert len(points) <= MAX_POINTS
        assert datetime.fromisoformat(points[0]["capturedAt"]).replace(tzinfo=timezone.utc) == start
        assert datetime.fromisoformat(points[-1]["capturedAt"]).replace(tzinfo=timezone.utc) == end
        assert max(p["cpuPercent"] for p in points) == 99
        assert max(p["networkRxBps"] for p in points) == 888888
        assert max(p["memoryUsedPercent"] for p in points) == 90
        assert all("containers" not in p and "workloads" not in p for p in points)
        assert summary["latest"]["containers"] == [{"trace": "x" * 1024}]
        assert len([s for s in reads if "server_metric_samples.containers" in s]) == 1
        assert "GROUP BY" in next(s for s in reads if "max(server_metric_samples.cpu_percent)" in s)
        legacy = await monitoring_summary(db, 35 * 24, source="history-proof")
        assert len(legacy["points"]) <= MAX_POINTS
        assert legacy["points"][0]["capturedAt"] == points[0]["capturedAt"]
        assert legacy["points"][-1] == summary["latest"]
        assert all("containers" in p and "workloads" in p for p in legacy["points"])
        assert (await monitoring_summary(db, source="missing", compact=True))["points"] == []


@pytest.mark.parametrize("outline", [False, True])
async def test_comparisons_release_authenticated_connection_before_channels_and_model(isolated_jobs_db, outline):
    model = "gpt-6.1-sol-all-in-one"
    async with session_factory() as db:
        user = await db.scalar(select(UserModel).where(UserModel.username == "admin"))
        await attach_admin_access(db, user)
        assert db.in_transaction()

        async def channels(*args):
            assert not db.in_transaction()
            return {"channels": [{"channel": "proof", "available": True}]}

        async def compare(**kwargs):
            assert not db.in_transaction()
            return []

        args = {"models": [model], "channels": {model: "proof"}}
        if outline:
            handler = comparisons.run_general_outline_comparison
            target = "compare_general_outlines"
            payload = comparisons.GeneralOutlineComparisonIn(**args, genre="proof", empty_shot_count=1, character_shot_count=0, total_duration=1)
        else:
            handler = comparisons.run_chat_comparison
            target = "compare_chat_models"
            payload = comparisons.ChatComparisonIn(**args, prompt="proof")
        with patch.object(comparisons, "_comparison_channels", channels), patch.object(comparisons, target, compare):
            result = await handler(payload, Request({"type": "http", "headers": []}), user, db)
        assert result == {"results": []}


async def test_user_cursor_search_ties_soft_deletes_and_role_query_count(isolated_jobs_db):
    from fastapi import HTTPException

    from app.admin_routes.users import list_users
    from app.models import UserAdminRoleModel

    created = datetime.now(timezone.utc)
    async with session_factory() as db:
        admin = await db.scalar(select(UserModel).where(UserModel.username == "admin"))
        await attach_admin_access(db, admin)
        await db.execute(
            insert(UserModel),
            [
                dict(
                    id=f"page-{i:03}",
                    username=f"lookup-{i:03}",
                    display_name="example_%" if i == 88 else "other",
                    role="admin" if i < 10 else "user",
                    password_hash="unused",
                    created_at=created,
                )
                for i in range(506)
            ],
        )
        await db.execute(insert(UserAdminRoleModel), [dict(id=f"grant-test-{i}", user_id=f"page-{i:03}", role_id="admin-role-super") for i in range(10)])
        hidden = await db.get(UserModel, "page-505")
        hidden.deleted_at = created
        await db.commit()
        with capture_queries(db) as reads:
            page = await list_users(admin, limit=500, db=db, paged=True, q="LOOKUP")
        assert len(reads) == 2
        assert "password_hash" not in reads[0] and "generation_preferences" not in reads[0]
        rows = page["items"]
        assert len(rows) == 500
        assert all(row["adminRoleCodes"] == ["super_admin"] and row["permissions"] for row in rows[:10])
        assert rows[10]["isSuperAdmin"] is False
        tail = await list_users(admin, limit=500, db=db, cursor=page["nextCursor"], q="lookup")
        assert tail["nextCursor"] is None
        assert [row["id"] for row in [*rows, *tail["items"]]] == [f"page-{i:03}" for i in range(505)]
        legacy = await list_users(admin, db=db, q="_%")
        assert isinstance(legacy, list) and [r["id"] for r in legacy] == ["page-088"]
        with pytest.raises(HTTPException) as exc:
            await list_users(admin, db=db, cursor="invalid")
        assert exc.value.status_code == 422


async def test_prompt_directory_only_reads_current_version_metadata(isolated_jobs_db):
    from app.admin_routes.prompt_templates import prompt_templates
    from app.models import PromptTemplateModel, PromptVersionModel

    async with session_factory() as db:
        admin = await db.scalar(select(UserModel).where(UserModel.username == "admin"))
        await attach_admin_access(db, admin)
        templates = list(await db.scalars(select(PromptTemplateModel).where(PromptTemplateModel.current_version_id.is_not(None)).limit(2)))
        assert len(templates) == 2
        (await db.get(PromptVersionModel, templates[0].current_version_id)).deleted_at = datetime.now(timezone.utc)
        templates[1].current_version_id = None
        await db.commit()
        with capture_queries(db) as statements:
            items = await prompt_templates(admin, db)
        assert len(statements) == 1 and "prompt_versions.content" not in statements[0]
        by_id = {item["id"]: item for item in items}
        assert len(by_id) >= len(templates)
        assert all(by_id[t.id]["currentVersion"] is None for t in templates)
        assert any(item["currentVersion"] for item in items)


async def test_billing_list_projects_only_metadata_and_keeps_other_model_options(isolated_jobs_db):
    import re

    from app.admin_routes.billing import video_billing
    from app.models import GenerationJobModel, VideoBillingRecordModel

    async with session_factory() as db:
        admin = await db.scalar(select(UserModel).where(UserModel.username == "admin"))
        await attach_admin_access(db, admin)
        for idx in range(2):
            db.add(
                GenerationJobModel(
                    id=f"bill-proof-{idx}",
                    kind="video",
                    request={"duration": "4", "trace": "x" * 20000},
                    result={"duration": 7 if idx == 0 else None, "actualWidth": 1920, "fps": 29.97, "trace": "x" * 20000},
                )
            )
            await db.flush()
            db.add(
                VideoBillingRecordModel(
                    id=f"r-{idx}",
                    generation_job_id=f"bill-proof-{idx}",
                    model=f"m{idx}",
                    generation_status="succeeded",
                    billing_status="priced",
                    raw_usage={"trace": "x" * 20000},
                    amount=idx + 1,
                )
            )
        await db.commit()
        with capture_queries(db) as reads:
            output = await video_billing(admin, db, model="m1", q="bill-proof")
        assert len(reads) == 3 and "video_billing_records.raw_usage" not in reads[0]
        assert not re.search(r"(?:SELECT|,)\s+generation_jobs\.(?:request|result)(?:,|\s+AS\s)", reads[0], re.I)
        assert output["models"] == ["m0", "m1"] and output["total"] == 1 and output["summary"]["totalAmount"] == 2
        item = output["items"][0]
        assert item["generationJobId"] == "bill-proof-1" and item["durationSeconds"] == 4
        assert item["actualWidth"] == 1920 and item["fps"] == 29.97
