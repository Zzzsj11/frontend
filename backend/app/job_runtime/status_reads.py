"""Read-only projections used to observe a user's generation jobs."""

from functools import lru_cache

from sqlalchemy import JSON, and_, case, func, literal_column, or_, select, type_coerce

from ..database import session_factory
from ..models import GenerationJobModel as G
from .public_response import RESULT_FIELDS, public_error, public_status
from .state import Job, _timestamp, needs_provider_reconciliation, public_phase


@lru_cache(maxsize=2)
def _result_column(dialect):
    """Aggregate only allowed top-level key/value pairs. An absent optional key stays absent."""
    if dialect == "postgresql":
        fields = func.json_each(G.result).table_valued("key", "value").alias("field")
        pairs = func.json_object_agg(fields.c.key, fields.c.value)
        json_type = func.json_typeof(G.result)
    else:
        fields = func.json_each(G.result).table_valued("key", "value", "type").alias("field")
        value = case((fields.c.type.in_(("object", "array")), func.json(fields.c.value)), else_=fields.c.value)
        pairs = func.json_group_object(fields.c.key, value)
        json_type = func.json_type(G.result)
    allowed = or_(*(and_(G.kind == kind, fields.c.key.in_(keys)) for kind, keys in RESULT_FIELDS.items()))
    aggregate = select(pairs).select_from(fields).where(allowed).correlate(G).scalar_subquery()
    return type_coerce(case((json_type == "object", func.coalesce(aggregate, literal_column("'{}'")))), JSON).label("result")


def _failed_evidence(dialect):
    # Some historical jobs have neither a phase nor a verified-failure marker.
    # Extract only the fields needed by the common Python reconciliation rules.
    make_object = func.json_build_object if dialect == "postgresql" else func.json_object
    terminal = G.request["_providerTerminalResponse"]

    def json_value(parent, key):
        # Native JSON types matter: a number does not identify a text task id,
        # and a legacy nonempty string such as "false" still requires review.
        return parent[key] if dialect == "postgresql" else func.json(parent.op("->")(key))

    evidence = make_object(
        "provider",
        G.provider,
        "task",
        G.provider_task_id,
        "key",
        G.idempotency_key,
        "legacyProvider",
        json_value(G.request, "_provider"),
        "override",
        json_value(G.request["_adminRetryOverride"], "platformTaskId"),
        "verified",
        json_value(G.request, "_verifiedFailureTaskId"),
        "outcome",
        json_value(G.request["_providerSubmissionResponse"], "videoCreateOutcome"),
        "terminalId",
        json_value(terminal, "id"),
        "terminalStatus",
        json_value(terminal, "status"),
        "terminalReview",
        json_value(terminal, "requires_reconciliation"),
    )
    return type_coerce(case((G.status == "failed", evidence)), JSON).label("evidence")


def _state(row):
    job = Job(id=row.id, kind=row.kind, status=row.status, progress=row.progress, phase=row.phase or "queued", error=row.error)
    if row.evidence:
        e = row.evidence
        job.provider, job.provider_task_id, job.idempotency_key = e["provider"], e["task"], e["key"]
        job.request = {
            "_provider": e["legacyProvider"],
            "_adminRetryOverride": {"platformTaskId": e["override"]},
            "_verifiedFailureTaskId": e["verified"],
            "_providerSubmissionResponse": {"videoCreateOutcome": e["outcome"]},
            "_providerTerminalResponse": {"id": e["terminalId"], "status": e["terminalStatus"], "requires_reconciliation": e["terminalReview"]},
        }
    return job


def _ownership(user_id):
    return (G.user_id == user_id, G.deleted_at.is_(None))


def _state_columns(dialect):
    return (G.id, G.kind, G.status, G.progress, G.phase, G.error, _failed_evidence(dialect))


async def read_statuses(db, user_id, ids, *, detailed=False):
    dialect = db.get_bind().dialect.name
    columns = [*_state_columns(dialect), _result_column(dialect)]
    if detailed:
        columns.extend((G.created_at, G.updated_at, G.attempt))
    rows = await db.execute(select(*columns).where(*_ownership(user_id), G.id.in_(ids)))
    statuses = []
    for row in rows:
        job = _state(row)
        job.result = row.result
        snapshot = public_status(job)
        if detailed:
            snapshot.update(created_at=_timestamp(row.created_at), updated_at=_timestamp(row.updated_at), attempt=row.attempt)
        statuses.append(snapshot)
    return statuses


async def read_job(job_id, user_id):
    async with session_factory() as db:
        rows = await read_statuses(db, user_id, [job_id], detailed=True)
    return rows[0] if rows else None


async def active_task_snapshots(db, user_id, task_id):
    latest = (
        select(G.id, func.row_number().over(partition_by=(G.storyboard_line_id, G.kind), order_by=(G.created_at.desc(), G.id.desc())).label("rank"))
        .where(*_ownership(user_id), G.project_task_id == task_id)
        .subquery()
    )
    rows = await db.execute(
        select(*_state_columns(db.get_bind().dialect.name), G.storyboard_line_id, G.created_at, G.provider_submitted_at).join(latest, latest.c.id == G.id).where(latest.c.rank == 1)
    )
    snapshots = []
    for row in rows:
        job = _state(row)
        phase = public_phase(job)
        if job.status in {"queued", "running"} or needs_provider_reconciliation(job) or phase == "video_create_failed":
            snapshots.append(
                {
                    "id": job.id,
                    "kind": job.kind,
                    "storyboardLineId": row.storyboard_line_id,
                    "progress": job.progress,
                    "phase": phase,
                    "error": public_error(job.error),
                    "createdAt": row.created_at.isoformat(),
                    "providerSubmittedAt": row.provider_submitted_at.isoformat() if row.provider_submitted_at else None,
                }
            )
    return snapshots
