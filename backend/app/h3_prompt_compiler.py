"""H3 request mode and reference metadata."""

from .schemas import VideoGenerationCreate


def detect_h3_mode(payload: VideoGenerationCreate) -> str:
    if payload.h3_mode != "auto":
        return payload.h3_mode
    if payload.image_urls or payload.video_urls or payload.audio_urls:
        return "reference"
    return "text"


def reference_bindings(payload: VideoGenerationCreate) -> dict[str, dict[str, str]]:
    bindings: dict[str, dict[str, str]] = {}
    for index, url in enumerate(payload.image_urls, 1):
        bindings[f"Picture {index}"] = {"type": "image", "url": url}
    for index, url in enumerate(payload.video_urls, 1):
        bindings[f"Video {index}"] = {"type": "video", "url": url}
    for index, url in enumerate(payload.audio_urls, 1):
        bindings[f"Audio {index}"] = {"type": "audio", "url": url, "usage": payload.h3_audio_usage}
    return bindings
