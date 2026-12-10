"""Run inside the matching MV backend container via the export-only Playwright entry."""

import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from sqlalchemy import func, or_, select

from app.database import session_factory
from app.models import (
    GenerationJobModel,
    LlmCallLogModel,
    ProjectModel,
    ProjectTaskModel,
    ShotAssetModel,
    StoryboardLineModel,
    TokenUsageModel,
    utcnow,
)
from app.oss_storage import OssStorage


async def main(config):
    if os.getenv("DEPLOYMENT_TIER", "local") != config["tier"]:
        raise RuntimeError("MV environment mismatch")
    uid, run = config["user"], config["run"]
    async with session_factory() as db:
        if config["action"] == "audit":
            from datetime import datetime

            since = datetime.fromisoformat(config["since"])
            counts = {}
            for model in (GenerationJobModel, LlmCallLogModel, TokenUsageModel):
                scope = or_(
                    model.agent_run_id == run,
                    model.test_run_id == run,
                    (model.user_id == uid)
                    & (model.project_id == config["project"])
                    & (model.created_at >= since),
                )
                query = select(func.count()).select_from(model).where(scope)
                if model is GenerationJobModel:
                    query = query.where(model.kind != "export")
                counts[model.__tablename__] = await db.scalar(query)
            return counts

        since = utcnow().isoformat()
        if config["action"] != "prepare":
            raise ValueError("Unknown acceptance action")
        if config.get("name"):
            project = (
                await db.scalars(
                    select(ProjectModel).where(
                        ProjectModel.user_id == uid,
                        ProjectModel.name == config["name"],
                        ProjectModel.deleted_at.is_(None),
                    )
                )
            ).one()
            return dict(id=project.id, name=project.name, since=since, owned=False)

        project_id = "project-" + uuid.uuid4().hex
        title = "导出下载验收 " + run
        with tempfile.TemporaryDirectory() as directory:
            clip = Path(directory) / "clip.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=blue:s=32x32:d=0.1",
                    "-threads",
                    "1",
                    "-pix_fmt",
                    "yuv420p",
                    str(clip),
                ],
                check=True,
            )
            size = clip.stat().st_size
            url = await OssStorage().put_file(
                f"users/{uid}/videos/{project_id}.mp4", clip, "video/mp4"
            )
        db.add(ProjectModel(id=project_id, user_id=uid, name=title))
        await db.flush()
        for i in range(4):
            task = ProjectTaskModel(
                id="task-" + uuid.uuid4().hex,
                project_id=project_id,
                title=f"验收{i + 1}",
                sort_order=i,
                status="ready",
            )
            db.add(task)
            await db.flush()
            line = StoryboardLineModel(
                id="line-" + uuid.uuid4().hex,
                project_task_id=task.id,
                generation_status="succeeded",
                shot_prompt="已完成验收分镜",
                scene_prompt="蓝色画面",
            )
            db.add(line)
            await db.flush()
            db.add(
                ShotAssetModel(
                    id="asset-" + uuid.uuid4().hex,
                    storyboard_line_id=line.id,
                    video_url=url,
                    cover_url="",
                    duration=0.1,
                    file_size=size,
                )
            )
        await db.commit()
        return dict(id=project_id, name=title, since=since, owned=True)


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main(json.loads(base64.b64decode(sys.argv[1]))))))
