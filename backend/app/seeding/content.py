from __future__ import annotations

from sqlalchemy import select

from app.models import PromptTemplateModel, PromptVersionModel, SongEmotionProfileModel, StoryboardOptionItemModel, utcnow
from app.prompts import DEFAULT_PROMPTS
from app.song_emotions import SONG_EMOTIONS
from app.storyboard_options import DEFAULT_AGE_GROUPS, DEFAULT_GENRE_TREE, DEFAULT_SEASONS, DEFAULT_VISUAL_STYLES, seed_item_id


async def seed_prompts(session) -> None:
    """内置提示词模板入库（幂等）：仅补缺；已存在的 key 不覆盖，保护后台已编辑内容。"""
    for key, spec in DEFAULT_PROMPTS.items():
        existing = (await session.execute(select(PromptTemplateModel).where(PromptTemplateModel.key == key))).scalar_one_or_none()
        if existing:
            continue
        template_id = f"pt-{key}"
        version_id = f"pv-{key}-v1"
        session.add(
            PromptVersionModel(
                id=version_id,
                template_id=template_id,
                version=1,
                content=spec["content"],
                change_note="内置默认",
                status="published",
                created_by="system",
                published_at=utcnow(),
            )
        )
        session.add(
            PromptTemplateModel(
                id=template_id,
                key=key,
                name=spec["name"],
                description=spec.get("description", ""),
                engine=spec.get("engine", "llm"),
                format=spec.get("format", "text"),
                variables=spec.get("variables", {}),
                required_fragments=spec.get("required_fragments", []),
                current_version_id=version_id,
                status="active",
            )
        )


async def seed_storyboard_options(session) -> None:
    """通用分镜选项入库（幂等）：仅补缺；记录已存在（含被后台软删）则跳过，保护后台编辑与删除。"""

    async def add_item(kind: str, name: str, parent_id: str | None, path: str, sort_order: int) -> str:
        item_id = seed_item_id(kind, path)
        if not await session.get(StoryboardOptionItemModel, item_id):
            cast_policy = "required" if kind == "genre" and path in {"流行歌曲/爱情积极", "流行歌曲/爱情消极"} else None
            session.add(
                StoryboardOptionItemModel(
                    id=item_id,
                    kind=kind,
                    parent_id=parent_id,
                    name=name,
                    sort_order=sort_order,
                    cast_policy=cast_policy,
                )
            )
        return item_id

    for index, name in enumerate(DEFAULT_SEASONS):
        await add_item("season", name, None, name, index)
    for index, name in enumerate(DEFAULT_AGE_GROUPS):
        await add_item("age_group", name, None, name, index)
    for index, name in enumerate(DEFAULT_VISUAL_STYLES):
        await add_item("visual_style", name, None, name, index)

    async def walk_genre(children: list, parent_id: str | None, parent_path: str) -> None:
        for index, child in enumerate(children):
            name, grandchildren = child if isinstance(child, tuple) else (child, [])
            path = f"{parent_path}/{name}" if parent_path else name
            child_id = await add_item("genre", name, parent_id, path, index)
            if grandchildren:
                await walk_genre(grandchildren, child_id, path)

    await walk_genre(DEFAULT_GENRE_TREE, None, "")


async def seed_songs(session) -> None:
    for song_code, payload in SONG_EMOTIONS.items():
        profile = await session.get(SongEmotionProfileModel, song_code)
        values = {
            "song_name": payload.get("歌名") or "",
            "artists": payload.get("歌星") or "",
            "lyrics": payload.get("歌词") or "",
            "primary_category": payload.get("一级分类"),
            "secondary_category": payload.get("二级分类"),
            "tertiary_category": payload.get("三级分类"),
            "material_category": payload.get("素材分类") or "",
            "seasons": payload.get("季节") or "",
            "atmosphere": payload.get("氛围基调") or "",
            "character_setting": payload.get("人物设定") or "",
            "status": int(payload.get("状态") or 2),
            "source_payload": payload,
        }
        # 曲库在首次部署时由静态文件初始化；一旦入库即由管理后台维护。
        # 已存在记录（包括软删除记录）绝不能在重启时被覆盖或复活。
        if not profile:
            session.add(SongEmotionProfileModel(song_code=song_code, **values))
