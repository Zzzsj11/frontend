"""Environment-specific media paths for the built-in portraits."""

from urllib.parse import unquote, urlsplit

from .config import settings
from .oss_storage import OssStorage, internal_read_url, public_host
from .storage import TosStorage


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
