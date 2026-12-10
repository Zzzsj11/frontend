"""Environment-specific media paths for the built-in portraits."""

import asyncio
import logging
from urllib.parse import unquote, urlsplit

import httpx

from .config import settings
from .oss_storage import OssStorage, internal_read_url, public_host
from .storage import TosStorage, is_tos_url, is_user_owned_tos_url

logger = logging.getLogger(__name__)


def portrait_key(code: str, thumbnail: bool = False) -> str:
    directory = "system/digital-humans"
    return f"{directory}/{'thumbnails/' if thumbnail else ''}{code}.jpg"


def legacy_portrait_url(key: str) -> str:
    return TosStorage._public_url(*TosStorage._bucket_for(key))


def portrait_url(key: str) -> str:
    if settings.storage_backend == "oss":
        return f"https://{public_host()}/{settings.oss_prefix}/{key}"
    return legacy_portrait_url(key)


def portrait_file_size(url: str) -> int | None:
    if settings.storage_backend != "oss" or not internal_read_url(url):
        return None
    key = unquote(urlsplit(url).path.lstrip("/"))
    size = OssStorage().bucket.head_object(key).content_length
    if size <= 0:
        raise RuntimeError("System portrait has no positive byte length")
    return size


async def try_portrait_file_size(url: str | None, user_id: str) -> int | None:
    if not url or not is_user_owned_tos_url(url, user_id):
        return None
    try:
        if is_tos_url(url):
            async with httpx.AsyncClient(timeout=3, follow_redirects=False) as client:
                response = await client.head(url, headers={"Accept-Encoding": "identity"})
                response.raise_for_status()
                size = int(response.headers.get("Content-Length", "0"))
                return size if size > 0 else None
        return await asyncio.wait_for(asyncio.to_thread(portrait_file_size, url), timeout=3)
    except Exception:
        logger.warning("Unable to read portrait file size; export will use estimated signing")
        return None
