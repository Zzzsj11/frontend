from __future__ import annotations

from io import BytesIO
from typing import Any
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_routes.audit import audit, iso
from app.auth import CurrentUser
from app.database import database_session
from app.models import SongEmotionProfileModel, utcnow
from app.rbac import SONG_EMOTIONS_MANAGE, SONG_EMOTIONS_READ, require_permission
from app.storyboard_options import load_general_storyboard_options

router = APIRouter(prefix="/api/admin", tags=["admin"])


class SongEmotionProfileIn(BaseModel):
    song_code: str = Field(min_length=5, max_length=80, pattern=r"^\d+$")
    song_name: str = Field(default="", max_length=255)
    artists: str = Field(default="", max_length=2000)
    lyrics: str = Field(default="", max_length=100000)
    primary_category: str | None = Field(default=None, max_length=255)
    secondary_category: str | None = Field(default=None, max_length=255)
    tertiary_category: str | None = Field(default=None, max_length=255)
    material_category: str = Field(default="", max_length=2000)
    seasons: str = Field(default="", max_length=120)
    atmosphere: str = Field(default="", max_length=8000)
    character_setting: str = Field(default="", max_length=8000)
    status: int = 2


class SongEmotionProfilePatch(BaseModel):
    song_name: str | None = Field(default=None, max_length=255)
    artists: str | None = Field(default=None, max_length=2000)
    lyrics: str | None = Field(default=None, max_length=100000)
    primary_category: str | None = Field(default=None, max_length=255)
    secondary_category: str | None = Field(default=None, max_length=255)
    tertiary_category: str | None = Field(default=None, max_length=255)
    material_category: str | None = Field(default=None, max_length=2000)
    seasons: str | None = Field(default=None, max_length=120)
    atmosphere: str | None = Field(default=None, max_length=8000)
    character_setting: str | None = Field(default=None, max_length=8000)
    status: int | None = None


def _clean_optional(value: str | None) -> str | None:
    return (value.strip() or None) if value is not None else None


def _song_payload(item: SongEmotionProfileModel) -> dict:
    return {
        "歌名": item.song_name,
        "歌星": item.artists,
        "歌词": item.lyrics,
        "一级分类": item.primary_category,
        "二级分类": item.secondary_category,
        "三级分类": item.tertiary_category,
        "素材分类": item.material_category,
        "季节": item.seasons,
        "氛围基调": item.atmosphere,
        "人物设定": item.character_setting,
        "状态": item.status,
    }


def _song_summary(item: SongEmotionProfileModel) -> dict:
    return {
        "songCode": item.song_code,
        "songName": item.song_name,
        "artists": item.artists,
        "lyrics": item.lyrics,
        "primaryCategory": item.primary_category,
        "secondaryCategory": item.secondary_category,
        "tertiaryCategory": item.tertiary_category,
        "materialCategory": item.material_category,
        "seasons": item.seasons,
        "atmosphere": item.atmosphere,
        "characterSetting": item.character_setting,
        "status": item.status,
        "createdAt": iso(item.created_at),
        "updatedAt": iso(item.updated_at),
    }


def _apply_song_values(item: SongEmotionProfileModel, values: dict) -> None:
    for key, value in values.items():
        if key in {"primary_category", "secondary_category", "tertiary_category"}:
            setattr(item, key, _clean_optional(value))
        elif isinstance(value, str):
            setattr(item, key, value.strip())
    item.source_payload = _song_payload(item)


async def _validate_song_taxonomy(db: AsyncSession, item: SongEmotionProfileModel, options: dict | None = None) -> None:
    options = options or await load_general_storyboard_options(db)
    primary = next((x for x in options["genres"] if x["value"] == item.primary_category), None)
    if not primary:
        raise HTTPException(422, "请选择有效的一级分类")
    secondary = None
    if item.secondary_category:
        secondary = next((x for x in primary.get("children", []) if x["value"] == item.secondary_category), None)
        if not secondary:
            raise HTTPException(422, "二级分类不属于所选一级分类")
    if item.tertiary_category:
        tertiary = next((x for x in (secondary or {}).get("children", []) if x["value"] == item.tertiary_category), None)
        if not tertiary:
            raise HTTPException(422, "三级分类不属于所选二级分类")
    seasons = [value for value in item.seasons.split("/") if value]
    if not seasons or any(value not in options["seasons"] for value in seasons) or ("通用" in seasons and len(seasons) > 1):
        raise HTTPException(422, "请选择有效的适用季节")
    item.material_category = "-".join(value for value in (item.primary_category, item.secondary_category, item.tertiary_category) if value)
    item.source_payload = _song_payload(item)


@router.get("/song-emotion-profiles")
async def song_emotion_profiles_list(
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
    q: str = "",
    primary_category: str = "",
    secondary_category: str = "",
    tertiary_category: str = "",
    limit: int = 50,
    offset: int = 0,
):
    require_permission(user, SONG_EMOTIONS_READ)
    limit = min(max(limit, 1), 200)
    offset = max(offset, 0)
    filters = [SongEmotionProfileModel.deleted_at.is_(None)]
    if q.strip():
        pattern = f"%{q.strip()}%"
        filters.append(
            or_(
                SongEmotionProfileModel.song_code.ilike(pattern),
                SongEmotionProfileModel.song_name.ilike(pattern),
                SongEmotionProfileModel.artists.ilike(pattern),
            )
        )
    for column, value in (
        (SongEmotionProfileModel.primary_category, primary_category),
        (SongEmotionProfileModel.secondary_category, secondary_category),
        (SongEmotionProfileModel.tertiary_category, tertiary_category),
    ):
        if value.strip():
            filters.append(column == value.strip())
    total = int((await db.execute(select(func.count()).select_from(SongEmotionProfileModel).where(*filters))).scalar_one())
    rows = list((await db.execute(select(SongEmotionProfileModel).where(*filters).order_by(SongEmotionProfileModel.song_code.desc()).limit(limit).offset(offset))).scalars().all())
    return {"total": total, "items": [_song_summary(item) for item in rows]}


SONG_EMOTION_XLSX_HEADERS = [
    "编号",
    "歌名",
    "歌星",
    "歌词",
    "一级分类",
    "二级分类",
    "三级分类",
    "素材分类",
    "季节",
    "氛围基调",
    "人物设定",
    "状态",
]


def _xlsx_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


@router.post("/song-emotion-profiles/import-xlsx")
async def song_emotion_profiles_import(
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(database_session),
    file: UploadFile = File(...),
):
    require_permission(user, SONG_EMOTIONS_MANAGE)
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(422, "仅支持 .xlsx 文件")
    content = await file.read(10 * 1024 * 1024 + 1)
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(413, "XLSX 文件不能超过 10MB")
    try:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
        sheet = workbook.active
        rows = sheet.iter_rows(values_only=True)
        headers = [_xlsx_text(value) for value in next(rows)]
    except (BadZipFile, InvalidFileException, OSError, ValueError, StopIteration) as exc:
        raise HTTPException(422, "无法读取 XLSX 文件或文件内容为空") from exc
    if headers != SONG_EMOTION_XLSX_HEADERS:
        raise HTTPException(422, f"表头必须依次为：{'、'.join(SONG_EMOTION_XLSX_HEADERS)}")

    records: list[tuple[int, dict[str, str]]] = []
    for row_number, values in enumerate(rows, start=2):
        cells = list(values[: len(headers)])
        if not any(value is not None and _xlsx_text(value) for value in cells):
            continue
        cells.extend([None] * (len(headers) - len(cells)))
        records.append((row_number, dict(zip(headers, map(_xlsx_text, cells), strict=True))))
    workbook.close()
    if not records:
        raise HTTPException(422, "XLSX 中没有可导入的数据")

    errors: list[str] = []
    codes: list[str] = []
    seen: set[str] = set()
    for row_number, record in records:
        code = record["编号"]
        if not code.isdigit() or len(code) < 5:
            errors.append(f"第 {row_number} 行：编号必须是至少5位数字")
        elif code in seen:
            errors.append(f"第 {row_number} 行：编号 {code} 在文件内重复")
        else:
            seen.add(code)
            codes.append(code)
        if not record["歌名"]:
            errors.append(f"第 {row_number} 行：歌名不能为空")

    existing = set((await db.execute(select(SongEmotionProfileModel.song_code).where(SongEmotionProfileModel.song_code.in_(codes)))).scalars().all())
    if existing:
        errors.append(f"以下编号已存在于数据库：{', '.join(sorted(existing))}")
    if errors:
        raise HTTPException(409, "；".join(errors[:20]))

    options = await load_general_storyboard_options(db)
    imported: list[SongEmotionProfileModel] = []
    for row_number, record in records:
        try:
            status = int(record["状态"] or "2")
        except ValueError as exc:
            raise HTTPException(422, f"第 {row_number} 行：状态必须是整数") from exc
        item = SongEmotionProfileModel(
            song_code=record["编号"],
            song_name=record["歌名"],
            artists=record["歌星"],
            lyrics=record["歌词"],
            primary_category=_clean_optional(record["一级分类"]),
            secondary_category=_clean_optional(record["二级分类"]),
            tertiary_category=_clean_optional(record["三级分类"]),
            material_category=record["素材分类"],
            seasons=record["季节"],
            atmosphere=record["氛围基调"],
            character_setting=record["人物设定"],
            status=status,
        )
        try:
            await _validate_song_taxonomy(db, item, options)
        except HTTPException as exc:
            raise HTTPException(422, f"第 {row_number} 行：{exc.detail}") from exc
        imported.append(item)

    db.add_all(imported)
    await db.flush()
    await audit(
        db,
        request,
        user,
        "song_emotion_profile.import",
        "song_emotion_profile",
        file.filename,
        None,
        {"count": len(imported), "songCodes": [item.song_code for item in imported]},
    )
    await db.commit()
    return {"ok": True, "imported": len(imported)}


@router.get("/song-emotion-profiles/{song_code}")
async def song_emotion_profile_detail(song_code: str, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_permission(user, SONG_EMOTIONS_READ)
    item = await db.get(SongEmotionProfileModel, song_code)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "歌曲情感档案不存在")
    return _song_summary(item)


@router.post("/song-emotion-profiles", status_code=201)
async def song_emotion_profile_create(payload: SongEmotionProfileIn, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_permission(user, SONG_EMOTIONS_MANAGE)
    code = payload.song_code.strip()
    existing = await db.get(SongEmotionProfileModel, code)
    if existing:
        raise HTTPException(409, "歌曲编号已存在（包括已删除记录）")
    item = SongEmotionProfileModel(song_code=code)
    _apply_song_values(item, payload.model_dump(exclude={"song_code"}))
    await _validate_song_taxonomy(db, item)
    db.add(item)
    await db.flush()
    await audit(db, request, user, "song_emotion_profile.create", "song_emotion_profile", code, None, _song_summary(item))
    await db.commit()
    return _song_summary(item)


@router.patch("/song-emotion-profiles/{song_code}")
async def song_emotion_profile_update(song_code: str, payload: SongEmotionProfilePatch, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_permission(user, SONG_EMOTIONS_MANAGE)
    item = await db.get(SongEmotionProfileModel, song_code)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "歌曲情感档案不存在")
    before = _song_summary(item)
    _apply_song_values(item, payload.model_dump(exclude_unset=True))
    await _validate_song_taxonomy(db, item)
    await db.flush()
    await audit(db, request, user, "song_emotion_profile.update", "song_emotion_profile", song_code, before, _song_summary(item))
    await db.commit()
    return _song_summary(item)


@router.delete("/song-emotion-profiles/{song_code}")
async def song_emotion_profile_delete(song_code: str, request: Request, user: CurrentUser, db: AsyncSession = Depends(database_session)):
    require_permission(user, SONG_EMOTIONS_MANAGE)
    item = await db.get(SongEmotionProfileModel, song_code)
    if not item or item.deleted_at is not None:
        raise HTTPException(404, "歌曲情感档案不存在")
    before = _song_summary(item)
    item.deleted_at = utcnow()
    await audit(db, request, user, "song_emotion_profile.delete", "song_emotion_profile", song_code, before, None)
    await db.commit()
    return {"ok": True}
