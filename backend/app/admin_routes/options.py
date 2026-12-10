from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_routes.audit import audit
from app.auth import CurrentUser
from app.database import database_session
from app.models import StoryboardOptionItemModel, utcnow
from app.rbac import STORYBOARD_OPTIONS_MANAGE, STORYBOARD_OPTIONS_READ, require_permission
from app.storyboard_options import OPTION_KINDS

router = APIRouter(prefix="/api/admin", tags=["admin"])


class StoryboardOptionIn(BaseModel):
    kind: str
    parent_id: str | None = None
    name: str
    sort_order: int | None = None
    cast_policy: str | None = None


class StoryboardOptionPatch(BaseModel):
    name: str | None = None
    sort_order: int | None = None
    cast_policy: str | None = None


class StoryboardOptionReorderIn(BaseModel):
    item_ids: list[str] = Field(min_length=1, max_length=500)


def _option_summary(x: StoryboardOptionItemModel) -> dict:
    return {
        "id": x.id,
        "kind": x.kind,
        "parentId": x.parent_id,
        "name": x.name,
        "sortOrder": x.sort_order,
        "castPolicy": x.cast_policy,
    }


def _validate_cast_policy(kind: str, value: str | None) -> str | None:
    if value is None:
        return None
    if kind != "genre" or value not in {"required", "optional_random"}:
        raise HTTPException(422, "人物选择策略无效")
    return value


def _validate_option_name(name: str) -> str:
    value = name.strip()
    if not value:
        raise HTTPException(422, "名称不能为空")
    if len(value) > 60:
        raise HTTPException(422, "名称过长（最多 60 字）")
    return value


async def _option_depth(db: AsyncSession, item: StoryboardOptionItemModel) -> int:
    depth = 1
    current = item
    while current.parent_id:
        parent = await db.get(StoryboardOptionItemModel, current.parent_id)
        if not parent or parent.deleted_at is not None:
            break
        depth += 1
        current = parent
    return depth


def _sibling_where(kind: str, parent_id: str | None):
    base = StoryboardOptionItemModel.parent_id.is_(None) if parent_id is None else StoryboardOptionItemModel.parent_id == parent_id
    return (
        StoryboardOptionItemModel.kind == kind,
        base,
        StoryboardOptionItemModel.deleted_at.is_(None),
    )


@router.get("/storyboard-options")
async def storyboard_options_list(kind: str, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    """平铺列表（未删除），前端按 parentId 组树；管理端需要看到完整结构而非仅树。"""
    require_permission(user, STORYBOARD_OPTIONS_READ)
    if kind not in OPTION_KINDS:
        raise HTTPException(422, "未知的选项类型")
    rows = (
        (
            await db.execute(
                select(StoryboardOptionItemModel)
                .where(StoryboardOptionItemModel.kind == kind, StoryboardOptionItemModel.deleted_at.is_(None))
                .order_by(StoryboardOptionItemModel.sort_order, StoryboardOptionItemModel.created_at)
            )
        )
        .scalars()
        .all()
    )
    return [_option_summary(x) for x in rows]


@router.post("/storyboard-options", status_code=201)
async def storyboard_option_create(payload: StoryboardOptionIn, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_permission(user, STORYBOARD_OPTIONS_MANAGE)
    if payload.kind not in OPTION_KINDS:
        raise HTTPException(422, "未知的选项类型")
    name = _validate_option_name(payload.name)
    parent = None
    if payload.parent_id:
        if payload.kind != "genre":
            raise HTTPException(422, "仅曲风分类支持子级")
        parent = await db.get(StoryboardOptionItemModel, payload.parent_id)
        if not parent or parent.kind != "genre" or parent.deleted_at is not None:
            raise HTTPException(422, "上级分类不存在")
        if await _option_depth(db, parent) >= 3:
            raise HTTPException(422, "曲风分类最多三级")
    parent_id = parent.id if parent else None
    duplicate = (await db.execute(select(StoryboardOptionItemModel).where(*_sibling_where(payload.kind, parent_id), StoryboardOptionItemModel.name == name))).scalar_one_or_none()
    if duplicate:
        raise HTTPException(409, "同级已存在同名选项")
    if payload.sort_order is not None:
        sort_order = payload.sort_order
    else:
        sort_order = (
            int((await db.execute(select(func.coalesce(func.max(StoryboardOptionItemModel.sort_order), -1)).where(*_sibling_where(payload.kind, parent_id)))).scalar_one()) + 1
        )
    item = StoryboardOptionItemModel(
        id=f"soi-{uuid.uuid4().hex[:16]}",
        kind=payload.kind,
        parent_id=parent_id,
        name=name,
        sort_order=sort_order,
        cast_policy=_validate_cast_policy(payload.kind, payload.cast_policy),
    )
    db.add(item)
    await audit(db, request, user, "storyboard_option.create", "storyboard_option_item", item.id, None, _option_summary(item))
    await db.commit()
    return _option_summary(item)


@router.patch("/storyboard-options/reorder")
async def storyboard_options_reorder(
    payload: StoryboardOptionReorderIn,
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
):
    """原子保存一个同级集合的完整顺序，杜绝两次交换更新留下重复序号。"""
    require_permission(user, STORYBOARD_OPTIONS_MANAGE)
    if len(payload.item_ids) != len(set(payload.item_ids)):
        raise HTTPException(422, "排序选项不能重复")

    requested = list(
        (
            await db.execute(
                select(StoryboardOptionItemModel).where(
                    StoryboardOptionItemModel.id.in_(payload.item_ids),
                    StoryboardOptionItemModel.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    if len(requested) != len(payload.item_ids):
        raise HTTPException(422, "排序包含不存在的选项")
    first = requested[0]
    if any(item.kind != first.kind or item.parent_id != first.parent_id for item in requested):
        raise HTTPException(422, "只能调整同级选项的顺序")

    siblings = list((await db.execute(select(StoryboardOptionItemModel).where(*_sibling_where(first.kind, first.parent_id)).with_for_update())).scalars().all())
    if {item.id for item in siblings} != set(payload.item_ids):
        raise HTTPException(422, "排序必须包含同级全部选项")

    by_id = {item.id: item for item in siblings}
    before = [item.id for item in sorted(siblings, key=lambda item: (item.sort_order, item.created_at))]
    for sort_order, item_id in enumerate(payload.item_ids):
        by_id[item_id].sort_order = sort_order
    await audit(
        db,
        request,
        user,
        "storyboard_option.reorder",
        "storyboard_option_item",
        first.parent_id or f"{first.kind}:root",
        {"order": before},
        {"order": payload.item_ids},
    )
    await db.commit()
    return {"ok": True, "items": [_option_summary(by_id[item_id]) for item_id in payload.item_ids]}


@router.patch("/storyboard-options/{item_id}")
async def storyboard_option_update(item_id: str, payload: StoryboardOptionPatch, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_permission(user, STORYBOARD_OPTIONS_MANAGE)
    item = await db.get(StoryboardOptionItemModel, item_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "选项不存在")
    before = _option_summary(item)
    if payload.name is not None:
        name = _validate_option_name(payload.name)
        duplicate = (
            await db.execute(
                select(StoryboardOptionItemModel).where(
                    *_sibling_where(item.kind, item.parent_id),
                    StoryboardOptionItemModel.name == name,
                    StoryboardOptionItemModel.id != item.id,
                )
            )
        ).scalar_one_or_none()
        if duplicate:
            raise HTTPException(409, "同级已存在同名选项")
        item.name = name
    if payload.sort_order is not None:
        item.sort_order = payload.sort_order
    if "cast_policy" in payload.model_fields_set:
        item.cast_policy = _validate_cast_policy(item.kind, payload.cast_policy)
    await audit(db, request, user, "storyboard_option.update", "storyboard_option_item", item.id, before, _option_summary(item))
    await db.commit()
    return _option_summary(item)


@router.delete("/storyboard-options/{item_id}")
async def storyboard_option_delete(item_id: str, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    """软删除；genre 级联软删除子孙，避免树断链孤儿。历史项目 config 存中文名不受影响。"""
    require_permission(user, STORYBOARD_OPTIONS_MANAGE)
    item = await db.get(StoryboardOptionItemModel, item_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "选项不存在")
    now = utcnow()
    targets = [item]
    if item.kind == "genre":
        frontier = [item.id]
        while frontier:
            children = list(
                (await db.execute(select(StoryboardOptionItemModel).where(StoryboardOptionItemModel.parent_id.in_(frontier), StoryboardOptionItemModel.deleted_at.is_(None))))
                .scalars()
                .all()
            )
            targets.extend(children)
            frontier = [child.id for child in children]
    for target in targets:
        target.deleted_at = now
    await audit(db, request, user, "storyboard_option.delete", "storyboard_option_item", item.id, _option_summary(item), {"cascadeCount": len(targets) - 1})
    await db.commit()
    return {"ok": True, "cascadeCount": len(targets) - 1}
