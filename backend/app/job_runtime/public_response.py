"""Fields that may leave the generation service through a user-facing job response."""

from ..error_logging import redact_error_text
from .state import automatic_reconciliation, needs_provider_reconciliation, public_phase

# Keep old jobs with missing optional fields readable. Raw upstream evidence stays in
# the durable job and the private worker snapshot used by accounting and recovery.
RESULT_FIELDS = {
    "image": ("urls", "thumbnailUrls"),
    "video": ("assetId", "videoUrl", "coverUrl", "coverThumbnailUrl", "duration", "actualDuration", "actualWidth", "actualHeight", "fps", "codec", "fileSize"),
    "storyboard_line": ("scenePrompt", "shotPrompt", "digitalHumanIds"),
    "ass_outline": ("taskId", "storyBibleVersion"),
    "general_outline": ("taskId", "storyBibleVersion"),
    "ass_segment_retry": ("taskId", "sceneIndex", "shotStart", "shotCount"),
    "chat": ("sessionId",),
    "prompt_optimization": ("optimizationTaskId",),
    "export": ("exportId", "archiveUrl", "archiveSize"),
    "mv_export": ("exportId", "archiveUrl", "archiveSize"),
    "billing_reconcile": ("processed", "priced", "failed", "excluded", "unpriced", "expired", "noUsage", "total", "platformRefreshed", "platformDeferred"),
}
LIST_FIELDS = {"urls", "thumbnailUrls", "digitalHumanIds"}


def public_result(kind, result):
    if not isinstance(result, dict):
        return None
    output = {}
    for key in RESULT_FIELDS.get(kind, ()):
        if key not in result:
            continue
        value = result[key]
        if key in LIST_FIELDS and isinstance(value, list):
            output[key] = [item for item in value if isinstance(item, str)]
        elif value is None or isinstance(value, (str, int, float)):
            output[key] = value
    return output


def public_error(error: str | None) -> str | None:
    return redact_error_text(error) if error else error


def public_status(job):
    return {
        "id": job.id,
        "kind": job.kind,
        "status": "running" if automatic_reconciliation(job) else job.status,
        "progress": job.progress,
        "result": public_result(job.kind, job.result),
        "error": public_error(job.error),
        "phase": public_phase(job),
        "retryAllowed": job.status not in {"queued", "running"} and not needs_provider_reconciliation(job),
    }
