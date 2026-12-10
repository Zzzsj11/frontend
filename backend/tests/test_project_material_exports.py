import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_multi_user import create_and_login_user
from test_mv_export import export_case as export_case

from app import worker_claims
from app.database import session_factory
from app.jobs import jobs
from app.material_exports import bundle as export_bundle
from app.material_exports import bundle_execution
from app.material_exports import export_routes as export_routes
from app.models import GenerationJobModel, MaterialExportModel, ProjectTaskModel, ShotAssetModel, StoryboardLineModel
from app.worker_claims import _claim_batch
from app.worker_runners import _runner


def test_project_material_batch_preflight_bundle_and_access(client, export_case, monkeypatch):
    headers, task_id = export_case
    project = client.get("/api/projects", headers=headers).json()[0]
    project_id = project["id"]
    assert project["tasks"][0]["videoProgress"] == {"completed": 2, "total": 2}
    second_task_id = f"{task_id}-second"

    async def add_second_task():
        async with session_factory() as db:
            db.add(ProjectTaskModel(id=second_task_id, project_id=project_id, title="第二个分镜"))
            await db.flush()
            db.add(StoryboardLineModel(id=f"{second_task_id}-l0", project_task_id=second_task_id))
            db.add(StoryboardLineModel(id=f"{second_task_id}-l1", project_task_id=second_task_id))
            await db.commit()

    asyncio.run(add_second_task())
    base = f"/api/projects/{project_id}/material-exports"
    plan = client.get(f"{base}/plan", headers=headers)
    assert plan.status_code == 409
    assert client.post(base, headers=headers).status_code == 409
    assert plan.json()["detail"] == "子项目「第二个分镜」还有2个子任务没有完成，请完成后再进行导出"
    assert client.post(f"/api/tasks/{task_id}/material-exports?project_batch=true", headers=headers).status_code == 409
    assert client.get(f"/api/tasks/{task_id}/material-exports", headers=headers).json() == []

    async def add_videos():
        async with session_factory() as db:
            for index in range(2):
                db.add(
                    ShotAssetModel(
                        id=f"{second_task_id}-s{index}",
                        storyboard_line_id=f"{second_task_id}-l{index}",
                        cover_url="",
                        video_url=f"https://test.tos/videos/{index}.mp4",
                        duration=4,
                    )
                )
            await db.commit()

    asyncio.run(add_videos())
    assert client.get(f"{base}/plan", headers=headers).json() == {"taskIds": [task_id, second_task_id]}
    assert client.post(f"{base}/bundle", headers=headers).status_code == 409
    batch = client.post(base, headers=headers)
    assert batch.status_code == 202
    assert [item["taskId"] for item in batch.json()] == [task_id, second_task_id]
    child_exports = [item["id"] for item in batch.json()]
    assert [item["id"] for item in client.post(base, headers=headers).json()] == child_exports
    assert [item["id"] for item in client.get(base, headers=headers).json()] == child_exports
    assert client.get("/api/projects", headers=headers).json()[0]["hasActiveMaterialExports"] is True

    async def child_exports_ready():
        async with session_factory() as db:
            for export_id in child_exports:
                row = await db.get(MaterialExportModel, export_id)
                row.status = "ready"
                row.archive_url = f"https://test.tos/{export_id}.zip"
            await db.commit()

    asyncio.run(child_exports_ready())
    assert all(item["status"] == "ready" for item in client.get(base, headers=headers).json())
    assert not client.get("/api/projects", headers=headers).json()[0].get("hasActiveMaterialExports")
    # Bundle admission and the download endpoint independently check ownership.
    monkeypatch.setattr(export_bundle, "is_user_owned_tos_url", lambda url, user: url.startswith("https://test.tos/"))
    monkeypatch.setattr(export_routes, "is_user_owned_tos_url", lambda url, user: url.startswith("https://test.tos/"))
    response = client.post(f"{base}/bundle", headers=headers)
    assert response.status_code == 202, response.text
    bundle = response.json()
    assert bundle["kind"] == "project_materials"
    assert bundle["metadata"]["downloadFilename"] == "MV.zip"
    assert client.post(f"{base}/bundle", headers=headers).json()["id"] == bundle["id"]
    _, foreign = create_and_login_user(client, "foreign-project-bundle")
    assert client.get(f"{base}/plan", headers=foreign).status_code == 404
    assert client.get(base, headers=foreign).status_code == 404
    assert client.post(f"{base}/bundle", headers=foreign).status_code == 404
    assert client.get(f"/api/material-exports/{bundle['id']}/download", headers=foreign).status_code == 404

    async def stream(key, members, markdown, progress, finishing):
        assert "/exports/projects/" in key and key.endswith(".zip")
        assert markdown is None and len(members) == 2
        assert [member["arcname"] for member in members] == ["ASS MV.zip", "第二个分镜.zip"]
        await progress(2, 1024)
        await finishing(2048, 1024)
        return "https://test.tos/bundle.zip", 2048

    monkeypatch.setattr(bundle_execution, "stream_material_zip", stream)
    sign = AsyncMock(return_value="https://download.example/bundle.zip")
    monkeypatch.setattr(export_routes, "sign_attachment_url", sign)

    async def run_bundle():
        async with session_factory() as db:
            job = jobs._from_model(await db.get(GenerationJobModel, bundle["jobId"]))
        return await _runner(job)(job)

    assert asyncio.run(run_bundle())["archiveSize"] == 2048
    assert client.get(f"/api/material-exports/{bundle['id']}/download", headers=headers).json() == {"url": "https://download.example/bundle.zip"}
    assert sign.await_args.args[1].endswith("UTF-8''MV.zip")


def test_worker_drains_one_project_before_claiming_the_next(monkeypatch):
    monkeypatch.setattr(worker_claims, "settings", replace(worker_claims.settings, export_concurrency=5))

    async def exercise():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(worker_claims, "session_factory", sessions)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(GenerationJobModel.__table__.create)
            async with sessions() as db:
                for project_id, count in (("first", 6), ("second", 30), ("third", 20)):
                    for index in range(count):
                        db.add(GenerationJobModel(id=f"{project_id}-{index:02d}", kind="export", project_id=project_id))
                    await db.flush()
                await db.commit()

            initial = await _claim_batch(("export",), (), "first-worker", "", 2)
            assert [job.project_id for job in initial] == ["first"] * 2
            following = await _claim_batch(("export",), (), "second-worker", "", 5)
            assert [job.project_id for job in following] == ["first"] * 3
            assert not await _claim_batch(("export",), (), "second-worker", "", 5)

            async with sessions() as db:
                await db.execute(update(GenerationJobModel).where(GenerationJobModel.id.in_([job.id for job in initial + following])).values(status="succeeded"))
                await db.commit()
            tail = await _claim_batch(("export",), (), "second-worker", "", 5)
            assert [job.project_id for job in tail] == ["first"]
            assert not await _claim_batch(("export",), (), "first-worker", "", 5)

            async with sessions() as db:
                await db.execute(update(GenerationJobModel).where(GenerationJobModel.id == tail[0].id).values(status="failed"))
                await db.commit()
            next_project = await _claim_batch(("export",), (), "first-worker", "", 5)
            assert [job.project_id for job in next_project] == ["second"] * 5
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_cancel_project_batch_preserves_previous_zip_and_is_owner_scoped(client, export_case, monkeypatch):
    headers, task_id = export_case
    project = client.get("/api/projects", headers=headers).json()[0]
    base = f"/api/projects/{project['id']}/material-exports"
    previous = client.post(f"/api/tasks/{task_id}/material-exports", headers=headers).json()

    async def prepare_archive():
        async with session_factory() as db:
            row = await db.get(MaterialExportModel, previous["id"])
            row.status, row.archive_url = "ready", "https://test.tos/previous.zip"
            job = await db.get(GenerationJobModel, previous["jobId"])
            job.status, job.phase = "succeeded", "succeeded"
            await db.commit()

    asyncio.run(prepare_archive())
    monkeypatch.setattr(export_bundle, "is_user_owned_tos_url", lambda url, user: url.startswith("https://test.tos/"))
    monkeypatch.setattr(export_routes, "is_user_owned_tos_url", lambda url, user: url.startswith("https://test.tos/"))
    monkeypatch.setattr(export_routes, "sign_attachment_url", AsyncMock(return_value="https://download.example/previous.zip"))
    batch = client.post(base, headers=headers).json()[0]
    cancel_path = f"{base}/{batch['metadata']['projectBatchId']}/cancel"
    _, foreign = create_and_login_user(client, "foreign-cancel-exports")
    assert client.post(cancel_path, headers=foreign).status_code == 404
    cancelled = client.post(cancel_path, headers=headers)
    assert cancelled.status_code == 200
    assert cancelled.json()[0]["status"] == "cancelled"
    assert client.post(cancel_path, headers=headers).json()[0]["status"] == "cancelled"
    assert client.get(f"/api/material-exports/{previous['id']}/download", headers=headers).status_code == 200

    bundle = client.post(f"{base}/bundle", headers=headers).json()
    assert bundle["kind"] == "project_materials"
    restored = client.get(f"{base}?include_active_bundle=true", headers=headers).json()
    assert restored[-1]["id"] == bundle["id"]
    bundle_cancel = client.post(f"{base}/{bundle['metadata']['projectBatchId']}/cancel", headers=headers)
    assert bundle_cancel.json()[0]["status"] == "cancelled"
    assert client.get("/api/projects", headers=headers).json()[0]["hasCancelledMaterialExports"] is True
    assert not any(item["kind"] == "project_materials" for item in client.get(f"{base}?include_active_bundle=true", headers=headers).json())
    restored = client.get(f"{base}?include_active_bundle=true&include_cancelled_bundle=true", headers=headers).json()
    assert restored[-1]["id"] == bundle["id"] and restored[-1]["status"] == "cancelled"
    assert client.get(f"/api/material-exports/{previous['id']}/download", headers=headers).status_code == 200

    manual = client.post(f"/api/tasks/{task_id}/material-exports", headers=headers).json()
    assert client.post(base, headers=headers).json()[0]["id"] == manual["id"]
    assert "projectBatchId" not in manual["metadata"]
    assert client.get(f"/api/material-exports/{manual['id']}", headers=headers).json()["status"] == "queued"
