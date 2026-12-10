"""Browser download names for material archives."""

import re

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import DigitalHumanModel, ProjectCastModel, ProjectTaskModel, ShotAssetModel, StoryboardLineCastModel, StoryboardLineModel


def zip_filename(names: list[str], config: dict, task_title: str) -> str:
    categories = [config.get(key) for key in ("genre", "secondary_category", "tertiary_category")]
    for parts in (names, categories, [task_title]):
        stem = "-".join(value.strip() for value in parts if isinstance(value, str) and value.strip())
        stem = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", stem).strip(" .")
        stem = stem.encode("utf-8")[:240].decode("utf-8", "ignore").rstrip(" .")
        if stem:
            if re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", stem, re.I):
                stem = "_" + stem
            return stem + ".zip"
    return "素材.zip"


async def material_filenames(db: AsyncSession, tasks: list[ProjectTaskModel], user_id: str) -> dict[str, str]:
    task_ids = [task.id for task in tasks]
    human, cast, line, role = DigitalHumanModel, ProjectCastModel, StoryboardLineModel, StoryboardLineCastModel
    visible = (human.deleted_at.is_(None), or_(human.scope == "system", human.user_id == user_id))
    task_cast = await db.execute(
        select(cast.project_task_id, human.id, human.name)
        .join(human, cast.digital_human_id == human.id)
        .where(cast.project_task_id.in_(task_ids), cast.deleted_at.is_(None), *visible)
        .order_by(cast.project_task_id, cast.sort_order, cast.id)
    )
    has_video = select(ShotAssetModel.id).where(ShotAssetModel.storyboard_line_id == line.id, ShotAssetModel.deleted_at.is_(None), ShotAssetModel.video_url != "").exists()
    line_cast = await db.execute(
        select(line.project_task_id, human.id, human.name)
        .select_from(line)
        .join(role, role.storyboard_line_id == line.id)
        .join(human, human.id == role.digital_human_id)
        .where(line.project_task_id.in_(task_ids), line.deleted_at.is_(None), role.deleted_at.is_(None), has_video, *visible)
        .order_by(line.project_task_id, line.sort_order, line.id, role.sort_order, role.id)
    )
    names = {task.id: {} for task in tasks}
    for rows in (task_cast, line_cast):
        for task_id, human_id, name in rows:
            names[task_id][human_id] = name
    # Project configurations also contain full outlines. Only these three values affect download names.
    keys = ("genre", "secondary_category", "tertiary_category")
    config = ProjectTaskModel.storyboard_config
    rows = await db.execute(select(ProjectTaskModel.id, *(config[key].label(key) for key in keys)).where(ProjectTaskModel.id.in_(task_ids)))
    configs = {row.id: {key: row._mapping[key] for key in keys} for row in rows}
    return {task.id: zip_filename(list(names[task.id].values()), configs.get(task.id, {}), task.title) for task in tasks}


async def material_filename(db: AsyncSession, task: ProjectTaskModel, user_id: str) -> str:
    return (await material_filenames(db, [task], user_id))[task.id]
