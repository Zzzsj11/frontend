import asyncio
from unittest.mock import AsyncMock

from test_multi_user import create_and_login_user
from test_mv_export import export_case as export_case

from app import domain
from app.database import session_factory
from app.jobs import jobs
from app.models import GenerationJobModel, MaterialExportModel, ProjectTaskModel, ShotAssetModel, StoryboardLineModel
from app.worker import _runner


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
    child_exports = [client.post(f"/api/tasks/{task}/material-exports?project_batch=true", headers=headers).json()["id"] for task in [task_id, second_task_id]]

    async def child_exports_ready():
        async with session_factory() as db:
            for export_id in child_exports:
                row = await db.get(MaterialExportModel, export_id)
                row.status = "ready"
                row.archive_url = f"https://test.tos/{export_id}.zip"
            await db.commit()

    asyncio.run(child_exports_ready())
    monkeypatch.setattr(domain, "is_user_owned_tos_url", lambda url, user: url.startswith("https://test.tos/"))
    response = client.post(f"{base}/bundle", headers=headers)
    assert response.status_code == 202, response.text
    bundle = response.json()
    assert bundle["kind"] == "project_materials"
    assert bundle["metadata"]["downloadFilename"] == "MV.zip"
    assert client.post(f"{base}/bundle", headers=headers).json()["id"] == bundle["id"]
    _, foreign = create_and_login_user(client, "foreign-project-bundle")
    assert client.get(f"{base}/plan", headers=foreign).status_code == 404
    assert client.post(f"{base}/bundle", headers=foreign).status_code == 404
    assert client.get(f"/api/material-exports/{bundle['id']}/download", headers=foreign).status_code == 404

    async def stream(key, members, markdown, progress, finishing):
        assert "/exports/projects/" in key and key.endswith(".zip")
        assert markdown is None and len(members) == 2
        assert [member["arcname"] for member in members] == ["ASS MV.zip", "第二个分镜.zip"]
        await progress(2, 1024)
        await finishing(2048, 1024)
        return "https://test.tos/bundle.zip", 2048

    monkeypatch.setattr(domain, "stream_material_zip", stream)
    sign = AsyncMock(return_value="https://download.example/bundle.zip")
    monkeypatch.setattr(domain, "sign_attachment_url", sign)

    async def run_bundle():
        async with session_factory() as db:
            job = jobs._from_model(await db.get(GenerationJobModel, bundle["jobId"]))
        return await _runner(job)(job)

    assert asyncio.run(run_bundle())["archiveSize"] == 2048
    assert client.get(f"/api/material-exports/{bundle['id']}/download", headers=headers).json() == {"url": "https://download.example/bundle.zip"}
    assert sign.await_args.args[1].endswith("UTF-8''MV.zip")
