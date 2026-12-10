"""Prepare the disposable PostgreSQL export queue and exercise Python against the same manifest as Go."""

import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from local_middleware_proof import restrict_network

OWNER = "go-export-owner"
PROJECT_A = "go-project-a"
TASK_A = "go-task-a"


async def seed():
    from app.database import session_factory
    from app.models import (
        GenerationJobModel,
        MaterialExportModel,
        ProjectModel,
        ProjectTaskModel,
        ShotAssetModel,
        StoryboardLineModel,
        UserModel,
        utcnow,
    )
    from app.storyboards.line_routes import select_current_shot

    async with session_factory.begin() as db:
        db.add(UserModel(id=OWNER, username=OWNER, password_hash="synthetic"))
        await db.flush()
        db.add_all(
            [
                ProjectModel(
                    id=f"go-project-{code}", user_id=OWNER, name=f"Project {code}"
                )
                for code in ("a", "b")
            ]
        )
        await db.flush()
        for suffix in ("a", "b", "bundle"):
            project = "go-project-b" if suffix == "b" else PROJECT_A
            db.add(
                ProjectTaskModel(
                    id=f"go-task-{suffix}", project_id=project, title=f"Task {suffix}"
                )
            )
        await db.flush()
        # Same sort_order exercises deterministic ordering for pre-existing duplicates.
        for number in (2, 1):
            db.add(
                StoryboardLineModel(
                    id=f"go-line-{number}",
                    project_task_id=TASK_A,
                    sort_order=2,
                    lyrics=f"镜头{number}",
                    scene_prompt="场景",
                    shot_prompt="镜头",
                )
            )
        await db.flush()
        for number, version, selected in (
            (1, "selected", False),
            (1, "history", True),
            (2, "latest", False),
            (2, "empty", False),
            (2, "removed", False),
        ):
            db.add(
                ShotAssetModel(
                    id=f"go-asset-{number}-{version}",
                    storyboard_line_id=f"go-line-{number}",
                    video_url=""
                    if version == "empty"
                    else f"https://source.invalid/{version}-{number}.mp4",
                    deleted_at=utcnow() if version == "removed" else None,
                    file_size=1234,
                    cover_url="",
                    duration=5,
                    is_current=selected,
                )
            )
        for suffix in ("a", "bundle", "b", "python", "python-cancel"):
            task = f"go-task-{suffix}" if suffix in ("a", "b", "bundle") else TASK_A
            project = "go-project-b" if suffix == "b" else PROJECT_A
            job_id, export_id = f"go-job-{suffix}", f"go-export-{suffix}"
            db.add(
                GenerationJobModel(
                    id=job_id,
                    kind="export",
                    user_id=OWNER,
                    project_id=project,
                    project_task_id=task,
                    request={"export_id": export_id},
                    generation_origin="agent_test",
                    agent_name="code-agent",
                    agent_run_id="local-export-proof",
                    test_run_id="local-export-proof",
                )
            )
            await db.flush()
            snapshot = (
                {
                    "members": [
                        {
                            "url": "https://source.invalid/member.zip",
                            "arcname": "member.zip",
                            "bytes": 30,
                        }
                    ]
                }
                if suffix == "bundle"
                else {}
            )
            db.add(
                MaterialExportModel(
                    id=export_id,
                    user_id=OWNER,
                    project_task_id=task,
                    generation_job_id=job_id,
                    export_kind="project_materials"
                    if suffix == "bundle"
                    else "materials",
                    input_snapshot=snapshot,
                    result_metadata={"projectBatchId": suffix},
                )
            )

    # The exports are already queued. Both workers must take the version selected
    # after submission, and ignore empty/deleted versions for the fallback shot.
    async with session_factory() as db:
        user = await db.get(UserModel, OWNER)
        await select_current_shot("go-line-1", "go-asset-1-selected", user, db)


async def python_results():
    from app.database import session_factory
    from app.jobs import jobs
    from app.material_exports import archive
    from app.material_exports.export_routes import cancel_project_material_exports
    from app.models import GenerationJobModel, MaterialExportModel, UserModel

    manifest = {}

    async def collect_manifest(key, items, markdown, progress, finishing):
        manifest.update(sources=items, markdown=markdown)
        await progress(len(items), sum(item["bytes"] for item in items))
        await finishing(3000, 2468)
        return "https://source.invalid/proof.zip", 3000

    async def execute(job):
        return await archive._run_material_export(job.request["export_id"], job)

    for suffix in ("python", "python-cancel"):
        job = await jobs.get(f"go-job-{suffix}")
        if suffix == "python-cancel":
            async with session_factory.begin() as db:
                row = await db.get(GenerationJobModel, job.id)
                row.status = "running"
            async with session_factory() as db:
                user = await db.get(UserModel, OWNER)
                await cancel_project_material_exports(PROJECT_A, suffix, user, db)
        with (
            patch.object(
                archive, "settings", replace(archive.settings, storage_backend="oss")
            ),
            patch.object(archive, "stream_material_zip", collect_manifest),
        ):
            try:
                await jobs.run_claimed(job, execute)
            except asyncio.CancelledError:
                if suffix != "python-cancel":
                    raise
        async with session_factory() as db:
            row = await db.get(GenerationJobModel, job.id)
            export = await db.get(MaterialExportModel, job.request["export_id"])
            states = (row.status, export.status, bool(export.archive_url))
            assert states == (
                ("succeeded", "ready", True)
                if suffix == "python"
                else ("cancelled", "cancelled", False)
            ), states
    assert [(s["url"], s["arcname"]) for s in manifest["sources"]] == [
        ("https://source.invalid/selected-1.mp4", "videos/01.mp4"),
        ("https://source.invalid/latest-2.mp4", "videos/02.mp4"),
    ]
    return manifest


async def main():
    from app.database import close_database
    from app.redis_store import close_redis

    try:
        await seed()
        Path(sys.argv[1]).write_text(
            json.dumps(await python_results(), ensure_ascii=False)
        )
    finally:
        await close_redis()
        await close_database()


if __name__ == "__main__":
    restrict_network()
    asyncio.run(main())
