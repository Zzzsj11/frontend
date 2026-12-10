from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from PIL import UnidentifiedImageError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.media_admission import validate_platform_references
from app.auth import CurrentUser
from app.database import database_session
from app.schemas import RemoteImportCreate
from app.storage import MAX_IMAGE_BYTES, get_storage, image_thumbnail, import_remote, safe_key
from app.upload_validation import ALLOWED_UPLOAD_TYPES

router = APIRouter()


def validate_media_upload(file: UploadFile) -> None:
    filename = file.filename or ""
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    content_type = (file.content_type or "").lower().split(";", 1)[0]
    if suffix not in ALLOWED_UPLOAD_TYPES or content_type not in ALLOWED_UPLOAD_TYPES[suffix]:
        raise HTTPException(422, "仅支持常见图片、视频和音频格式，且文件扩展名必须与 MIME 类型一致")


@router.post("/api/uploads")
async def upload(user: CurrentUser, file: UploadFile = File(...), category: str = "uploads") -> dict:
    validate_media_upload(file)
    limit = MAX_IMAGE_BYTES if (file.content_type or "").startswith("image/") else 100 * 1024**2
    content = await file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(413, f"文件不能超过 {limit // 1024**2}MB")
    key = safe_key(f"users/{user.id}/{category}", file.filename or "upload.bin")
    if (file.content_type or "").startswith("image/"):
        try:
            thumbnail = await image_thumbnail(content, file.content_type)
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise HTTPException(422, "图片文件无法解析") from exc
        storage = get_storage()
        url = await storage.put_bytes(key, content, file.content_type)
        thumbnail_url = await storage.put_bytes(f"{key.rsplit('.', 1)[0]}-thumbnail.jpg", thumbnail, "image/jpeg")
    else:
        from ..upload_validation import validate_av_content

        await validate_av_content(file.filename or "", file.content_type or "", content)
        url = await get_storage().put_bytes(key, content, file.content_type)
        thumbnail_url = None
    return {"url": url, "thumbnailUrl": thumbnail_url, "key": key, "filename": file.filename}


@router.post("/api/uploads/import")
async def remote_import(payload: RemoteImportCreate, user: CurrentUser, db: AsyncSession = Depends(database_session)) -> dict:
    async def authorize(url: str):
        await validate_platform_references(db, user.id, [url])

    await authorize(payload.url)
    try:
        url = await import_remote(payload.url, f"users/{user.id}/{payload.category}", payload.filename, validate_media=True, authorize_source=authorize)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"url": url}
