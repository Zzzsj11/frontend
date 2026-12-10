from __future__ import annotations

from app.media_providers.generation import generate_image, generate_video
from app.media_providers.recovery import check_existing_image, resume_generation

from .chat import chat_manager
from .jobs import Job
from .material_exports.archive import _run_material_export
from .material_exports.bundle_execution import run_project_material_bundle
from .schemas import ImageGenerationCreate, VideoGenerationCreate
from .storyboards.execution import run_storyboard_job
from .worker_recovery import REPLAYABLE_INTERNAL_KINDS


def _runner(job: Job):
    request = dict(job.request or {})
    public_request = {key: value for key, value in request.items() if not key.startswith("_")}
    if job.provider_task_id:
        if job.kind == "image" and request.get("_checkOriginalImage"):
            return check_existing_image
        return resume_generation
    if job.kind == "image":
        payload = ImageGenerationCreate.model_validate(public_request)
        return lambda item: generate_image(payload, item)
    if job.kind == "video":
        payload = VideoGenerationCreate.model_validate(public_request)
        return lambda item: generate_video(payload, item)
    if job.kind == "mv_export":
        from .mv_export import run_video_export

        return lambda item: run_video_export(str(request.get("export_id") or ""), item)
    if job.kind == "export":
        export_id = str(request.get("export_id") or "")
        runner = run_project_material_bundle if request.get("project_bundle") else _run_material_export
        return lambda item: runner(export_id, item)
    if job.kind == "chat":
        session_id = str(request.get("session_id") or "")
        return lambda item: chat_manager.run_persisted(session_id, item)
    if job.kind == "billing_reconcile":
        from .video_billing import run_video_billing_reconciliation

        return run_video_billing_reconciliation
    if job.kind == "prompt_optimization":
        from .creative import run_prompt_optimization_job

        return run_prompt_optimization_job
    if job.kind in REPLAYABLE_INTERNAL_KINDS:
        return run_storyboard_job
    raise RuntimeError(f"unsupported worker job kind: {job.kind}")
