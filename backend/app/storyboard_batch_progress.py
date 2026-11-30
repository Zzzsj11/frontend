"""Read aggregate progress without transferring per-line prompts or job payloads."""

from fastapi import HTTPException
from sqlalchemy import case, func, literal, select, union_all

from .jobs import unverified_video_failure, video_query_identity
from .models import GenerationJobModel, ProjectModel, ProjectTaskModel, StoryboardLineModel


async def batch_progress(db, user_id, task):
    config = task.storyboard_config or {}
    batch_id = config.get("creationBatchId")
    if not config.get("serverManaged") or not batch_id:
        raise HTTPException(404, "该子项目不属于服务端生成批次")
    group = ProjectTaskModel
    line = StoryboardLineModel
    job = GenerationJobModel
    random = task.storyboard_type == "general_random"
    group_columns = [group.id, group.status]
    if not random:
        latest_outline = (
            select(job.status)
            .where(job.project_task_id == group.id, job.user_id == user_id, job.kind == "general_outline", job.deleted_at.is_(None))
            .order_by(job.created_at.desc(), job.id.desc())
            .limit(1)
            .scalar_subquery()
        )
        group_columns.append(latest_outline.label("outline_status"))
    groups = (
        select(*group_columns)
        .join(ProjectModel, ProjectModel.id == group.project_id)
        .where(
            group.project_id == task.project_id,
            ProjectModel.user_id == user_id,
            ProjectModel.deleted_at.is_(None),
            group.storyboard_type == task.storyboard_type,
            group.storyboard_config["creationBatchId"].as_string() == batch_id,
            group.deleted_at.is_(None),
        )
        .cte("batch_groups")
    )
    if random:
        has_provider_task = job.provider_task_id.is_not(None) & (job.provider_task_id != "")
        needs_check = job.phase.in_(("manual_review", "auto_reconciling")) | unverified_video_failure()
        bucket = case(
            (job.status == "succeeded", "succeeded"),
            (job.status == "cancelled", "failed"),
            (needs_check & (has_provider_task | video_query_identity()), "reconciling"),
            (needs_check, "needsReview"),
            (job.status == "failed", "failed"),
            ((job.status == "running") | has_provider_task, "running"),
            else_="queued",
        )
        # Task/line deletion soft-deletes its jobs in the same transaction. Compare the
        # two job columns directly; joining 10,000 lines on a computed ID can turn into
        # a quadratic nested loop before PostgreSQL has collected statistics.
        states = (
            select(bucket.label("bucket"))
            .select_from(job)
            .where(
                job.project_task_id.in_(select(groups.c.id)),
                job.user_id == user_id,
                job.kind == "video",
                job.deleted_at.is_(None),
                job.id == literal("job-") + job.storyboard_line_id,
            )
        )
    else:
        executing = (
            select(job.id)
            .where(
                job.storyboard_line_id == line.id,
                job.user_id == user_id,
                job.kind == "storyboard_line",
                job.status == "running",
                job.deleted_at.is_(None),
            )
            .exists()
        )
        bucket = case(
            (line.generation_status == "succeeded", "succeeded"),
            (line.generation_status == "failed", "failed"),
            ((groups.c.status == "outline_failed") | groups.c.outline_status.in_(("failed", "cancelled")), "failed"),
            ((line.generation_status == "running") & executing, "running"),
            else_="queued",
        )
        states = select(bucket.label("bucket")).select_from(groups).join(line, line.project_task_id == groups.c.id).where(line.deleted_at.is_(None))
    states = states.subquery()
    rows = await db.execute(
        union_all(
            select(literal("groups"), func.count()).select_from(groups),
            select(states.c.bucket, func.count()).group_by(states.c.bucket),
        )
    )
    counts = dict(rows.all())
    queued, failed, succeeded = (counts.get(name, 0) for name in ("queued", "failed", "succeeded"))
    reconciling, review = counts.get("reconciling", 0), counts.get("needsReview", 0)
    running = counts.get("running", 0) + reconciling + review
    return {
        "batchId": batch_id,
        "kind": "video" if random else "storyboard_line",
        "groupCount": counts["groups"],
        "total": queued + running + failed + succeeded,
        "queued": queued,
        "running": running,
        "succeeded": succeeded,
        "failed": failed,
        "reconciling": reconciling,
        "needsReview": review,
        "terminal": queued + running == 0,
    }
