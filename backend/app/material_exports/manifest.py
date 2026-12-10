from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import session_factory
from app.models import (
    DigitalHumanModel,
    ProjectCastModel,
    ProjectModel,
    ProjectTaskModel,
    ShotAssetModel,
    StoryboardLineCastModel,
    StoryboardLineModel,
)
from app.system_human_media import try_portrait_file_size


@dataclass
class MaterialSources:
    project_name: str
    task_title: str
    overall_prompt: str
    lines: list[dict]
    assets: list[dict]
    humans: list[dict]


async def load_sources(session: AsyncSession, task: ProjectTaskModel, project: ProjectModel) -> MaterialSources:
    lines = list(
        (
            await session.execute(
                select(StoryboardLineModel)
                .where(StoryboardLineModel.project_task_id == task.id, StoryboardLineModel.deleted_at.is_(None))
                .order_by(StoryboardLineModel.sort_order, StoryboardLineModel.id)
            )
        )
        .scalars()
        .all()
    )
    shot = ShotAssetModel
    selected = (
        select(
            shot.id,
            shot.storyboard_line_id.label("line_id"),
            shot.video_url,
            shot.file_size,
            func.row_number().over(partition_by=shot.storyboard_line_id, order_by=(shot.is_current.desc(), shot.created_at.desc(), shot.id.desc())).label("rank"),
        )
        .where(shot.storyboard_line_id.in_([line.id for line in lines]), shot.deleted_at.is_(None), shot.video_url != "")
        .subquery()
    )
    shot_assets = await session.execute(select(selected.c.id, selected.c.line_id, selected.c.video_url, selected.c.file_size).where(selected.c.rank == 1))
    task_cast_ids = list(
        (
            await session.execute(
                select(ProjectCastModel.digital_human_id)
                .where(ProjectCastModel.project_task_id == task.id, ProjectCastModel.deleted_at.is_(None))
                .order_by(ProjectCastModel.sort_order, ProjectCastModel.id)
            )
        )
        .scalars()
        .all()
    )
    line_cast_ids = list(
        (
            await session.execute(
                select(StoryboardLineCastModel.digital_human_id)
                .where(
                    StoryboardLineCastModel.storyboard_line_id.in_([line.id for line in lines]) if lines else False,
                    StoryboardLineCastModel.deleted_at.is_(None),
                )
                .order_by(StoryboardLineCastModel.sort_order, StoryboardLineCastModel.id)
            )
        )
        .scalars()
        .all()
    )
    human_ids = list(dict.fromkeys([*task_cast_ids, *line_cast_ids]))
    humans_by_id = {
        human.id: human
        for human in (
            (
                await session.execute(
                    select(DigitalHumanModel).where(
                        DigitalHumanModel.id.in_(human_ids) if human_ids else False,
                        DigitalHumanModel.deleted_at.is_(None),
                        or_(DigitalHumanModel.scope == "system", DigitalHumanModel.user_id == project.user_id),
                    )
                )
            )
            .scalars()
            .all()
        )
    }
    project_name, task_title, overall_prompt = project.name, task.title, task.overall_prompt
    line_values = [{"id": line.id, "lyrics": line.lyrics, "shot_type": line.shot_type, "scene_prompt": line.scene_prompt, "shot_prompt": line.shot_prompt} for line in lines]
    asset_values = [dict(row) for row in shot_assets.mappings()]
    human_values = [
        {
            "id": human.id,
            "name": human.name,
            "asset_code": human.asset_code,
            "avatar_url": human.avatar_url,
            "file_size": human.avatar_file_size,
            "scope": human.scope,
        }
        for human_id in human_ids
        if (human := humans_by_id.get(human_id)) and human.avatar_url
    ]
    return MaterialSources(project_name, task_title, overall_prompt, line_values, asset_values, human_values)


async def complete_portrait_sizes(humans: list[dict], user_id: str) -> None:
    for human in humans:
        if human["scope"] == "private" and human["file_size"] is None:
            size = await try_portrait_file_size(human["avatar_url"], user_id)
            if size is not None:
                human["file_size"] = size
                async with session_factory() as session:
                    await session.execute(
                        update(DigitalHumanModel)
                        .where(
                            DigitalHumanModel.id == human["id"],
                            DigitalHumanModel.user_id == user_id,
                            DigitalHumanModel.scope == "private",
                            DigitalHumanModel.deleted_at.is_(None),
                            DigitalHumanModel.avatar_url == human["avatar_url"],
                            DigitalHumanModel.avatar_file_size.is_(None),
                        )
                        .values(avatar_file_size=size)
                    )
                    await session.commit()


def archive_members(sources: MaterialSources) -> tuple[list[dict], str]:
    current_by_line = {asset["line_id"]: asset for asset in sources.assets}
    downloads: list[dict] = []
    for index, line in enumerate(sources.lines, start=1):
        asset = current_by_line.get(line["id"])
        if asset:
            downloads.append({"url": asset["video_url"], "arcname": f"videos/{index:02d}.mp4", "bytes": asset["file_size"]})
    human_filenames: list[tuple[dict, str]] = []
    for index, human in enumerate(sources.humans, start=1):
        source_suffix = Path(urlsplit(human["avatar_url"]).path).suffix.lower()
        suffix = source_suffix if source_suffix in {".jpg", ".jpeg", ".png", ".webp"} else ".jpg"
        filename = f"{index:02d}-{human['asset_code'] or human['id']}{suffix}"
        human_filenames.append((human, filename))
        downloads.append({"url": human["avatar_url"], "arcname": f"characters/{filename}", "bytes": human["file_size"]})
    markdown = [f"# {sources.project_name} · {sources.task_title}", "", "## 整体提示词", "", sources.overall_prompt or "（未填写）", "", "## 分镜提示词", ""]
    for index, line in enumerate(sources.lines, start=1):
        markdown.extend(
            [
                f"### {index:02d}. {line['lyrics'] or line['shot_type'] or '分镜'}",
                "",
                f"- 场景：{line['scene_prompt']}",
                f"- 镜头：{line['shot_prompt']}",
                "",
            ]
        )
    if human_filenames:
        markdown.extend(["## 人物素材", ""])
    for human, filename in human_filenames:
        markdown.extend([f"- {human['name']}：`characters/{filename}`", ""])
    return downloads, "\n".join(markdown)
