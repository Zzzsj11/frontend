from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import httpx

from app import storage
from app.media_providers import errors


async def _archive_h3_video_to_tos(source_url: str, owner_prefix: str, filename: str) -> str:
    """Archive a completed H3 result while preserving the failing pipeline stage in user-facing errors."""
    try:
        return await storage.import_remote(source_url, owner_prefix, filename)
    except ValueError as exc:
        raise errors.ProviderError(f"H3 已生成成功，但归档到 TOS 失败：供应商视频地址未通过下载安全校验（{exc}）") from exc


async def _video_first_frame(video_url: str, task_id: str, user_id: str | None) -> tuple[str, str]:
    """Extract the default shot cover from the generated video's first frame."""
    with tempfile.TemporaryDirectory(prefix="mvagent-cover-") as temp_dir:
        video_path = Path(temp_dir) / "source.mp4"
        cover_path = Path(temp_dir) / "cover.jpg"
        try:
            await storage.download_public_url_to_path(video_url, video_path)
        except (httpx.HTTPError, ValueError) as exc:
            raise errors.ProviderError(f"下载视频以提取首帧失败：{exc}") from exc
        await extract_video_cover(video_path, cover_path)
        return await storage.put_image_with_thumbnail(storage.safe_key(f"users/{user_id}/generated/covers", f"{task_id}.jpg"), cover_path.read_bytes(), "image/jpeg")


async def extract_video_cover(video_path: Path, cover_path: Path) -> None:
    from imageio_ffmpeg import get_ffmpeg_exe

    process = await asyncio.create_subprocess_exec(
        get_ffmpeg_exe(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-ss",
        "0",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(cover_path),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await _communicate_bounded(process)
    if process.returncode or not cover_path.is_file():
        raise errors.ProviderError(f"提取视频首帧失败：{stderr.decode(errors='replace')[:300]}")


async def _communicate_bounded(process, timeout_seconds: float = 60):
    """探测/首帧子进程超时或取消时回收，避免占满 Worker。"""
    try:
        return await asyncio.wait_for(process.communicate(), timeout=timeout_seconds)
    except (TimeoutError, asyncio.CancelledError):
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()
        raise
