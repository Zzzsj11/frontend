from __future__ import annotations

import asyncio

from sqlalchemy import select

from app.config import settings
from app.headshot_assets import HEADSHOT_ASSETS
from app.models import DigitalHumanModel, DigitalHumanStyleModel, utcnow
from app.system_human_media import portrait_file_size, portrait_key, portrait_url
from app.system_humans import SYSTEM_HUMAN_ASSET_URLS, SYSTEM_HUMANS


async def seed_characters(session) -> None:
    system_style_specs = [
        ("style-system-male", "男", 0),
        ("style-system-female", "女", 1),
        ("style-system-child", "儿童", 2),
    ]
    system_styles = {}
    for style_id, style_name, sort_order in system_style_specs:
        style = await session.get(DigitalHumanStyleModel, style_id)
        if not style:
            style = DigitalHumanStyleModel(id=style_id, user_id=None, name=style_name, scope="system", sort_order=sort_order)
            session.add(style)
        else:
            style.name, style.scope, style.sort_order, style.deleted_at = style_name, "system", sort_order, None
        system_styles[style_name] = style
    await session.flush()

    desired_ids = {f"dh-system-{item['asset_code']}" for item in SYSTEM_HUMANS}
    old_humans = list((await session.execute(select(DigitalHumanModel).where(DigitalHumanModel.scope == "system", DigitalHumanModel.deleted_at.is_(None)))).scalars().all())
    for old in old_humans:
        if old.id not in desired_ids:
            old.deleted_at = utcnow()
    old_styles = list(
        (
            await session.execute(
                select(DigitalHumanStyleModel).where(
                    DigitalHumanStyleModel.scope == "system",
                    DigitalHumanStyleModel.id.not_in([item[0] for item in system_style_specs]),
                    DigitalHumanStyleModel.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for old in old_styles:
        old.deleted_at = utcnow()

    for data in SYSTEM_HUMANS:
        human_id = f"dh-system-{data['asset_code']}"
        headshot = HEADSHOT_ASSETS.get(human_id, {})
        human = await session.get(DigitalHumanModel, human_id)
        style = system_styles[data["category"]]
        avatar_url = portrait_url(portrait_key(data["asset_code"]))
        thumbnail_url = portrait_url(portrait_key(data["asset_code"], thumbnail=True))
        if settings.storage_backend != "oss":
            avatar_url = headshot.get("avatar_url", avatar_url)
            thumbnail_url = headshot.get("avatar_thumbnail_url", thumbnail_url)
        asset_avatar_url = SYSTEM_HUMAN_ASSET_URLS.get(data["asset_code"])
        asset_avatar_url = headshot.get("asset_avatar_url", asset_avatar_url)
        recorded_size = headshot.get("avatar_file_size")
        if type(recorded_size) is not int or recorded_size <= 0:
            recorded_size = None
        if not human:
            human = DigitalHumanModel(
                id=human_id,
                user_id=None,
                style_id=style.id,
                source="builtin",
                scope="system",
                status="active",
                avatar_prompt=data["system_prompt"],
                description=data["appearance_style"],
                avatar_url=avatar_url,
                avatar_file_size=(recorded_size if avatar_url == headshot.get("avatar_url") else None) or await asyncio.to_thread(portrait_file_size, avatar_url),
                avatar_thumbnail_url=thumbnail_url,
                asset_avatar_url=asset_avatar_url,
                **{key: value for key, value in data.items() if key != "category"},
            )
            session.add(human)
        else:
            human.style_id, human.deleted_at, human.status = style.id, None, "active"
            # 保留 Alembic 迁移选定的头像版本，启动时仅补缺失值。
            if not human.avatar_url:
                human.avatar_url = avatar_url
                human.avatar_file_size = None
            if human.avatar_file_size is None:
                human.avatar_file_size = (recorded_size if human.avatar_url == headshot.get("avatar_url") else None) or await asyncio.to_thread(
                    portrait_file_size, human.avatar_url
                )
            if not human.avatar_thumbnail_url:
                human.avatar_thumbnail_url = thumbnail_url
            # 系统人物重制后会重新注册供应商资产；启动 seed 不得用代码中的历史
            # asset:// 覆盖数据库里已经切换完成的新资产。仅为旧库缺失字段兜底。
            if not human.asset_avatar_url:
                human.asset_avatar_url = asset_avatar_url
            if "/neutral-" not in (human.avatar_url or ""):
                human.avatar_prompt, human.description = data["system_prompt"], data["appearance_style"]
                for key, value in data.items():
                    if key == "category":
                        continue
                    setattr(human, key, value)
        # Existing URLs change only through the matching reviewed migration.
        # Apply this overlay's identity text only to this exact asset version.
        if headshot and human.avatar_url == headshot.get("avatar_url"):
            for key, value in headshot.items():
                if key not in {"avatar_url", "avatar_thumbnail_url", "asset_avatar_url"}:
                    setattr(human, key, value)
