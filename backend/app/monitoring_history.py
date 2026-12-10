"""Bounded database reads for server monitoring charts and legacy full snapshots."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import extract, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import ServerMetricSampleModel

MAX_POINTS = 300


def used_percent(used: int | float, total: int | float) -> float:
    return round(float(used) / float(total) * 100, 2) if total else 0.0


def metric_json(item: ServerMetricSampleModel) -> dict[str, Any]:
    memory_used = used_percent(item.memory_total_bytes - item.memory_available_bytes, item.memory_total_bytes)
    disk_used = used_percent(item.disk_total_bytes - item.disk_available_bytes, item.disk_total_bytes)
    return {
        "capturedAt": item.captured_at.isoformat(),
        "cpuPercent": item.cpu_percent,
        "cpuIowaitPercent": item.cpu_iowait_percent,
        "load": [item.load_1, item.load_5, item.load_15],
        "memoryUsedPercent": memory_used,
        "memoryTotalBytes": item.memory_total_bytes,
        "memoryAvailableBytes": item.memory_available_bytes,
        "swapTotalBytes": item.swap_total_bytes,
        "swapFreeBytes": item.swap_free_bytes,
        "diskUsedPercent": disk_used,
        "diskTotalBytes": item.disk_total_bytes,
        "diskAvailableBytes": item.disk_available_bytes,
        "networkTxBps": item.network_tx_bps,
        "networkRxBps": item.network_rx_bps,
        "diskReadBps": item.disk_read_bps,
        "diskWriteBps": item.disk_write_bps,
        "diskReadIops": item.disk_read_iops,
        "diskWriteIops": item.disk_write_iops,
        "filesystems": item.filesystems,
        "interface": item.interface,
        "containers": item.containers,
        "workloads": item.workloads,
    }


def _chart_point(row):
    return {
        "capturedAt": row.capturedAt.isoformat(),
        "cpuPercent": row.cpuPercent,
        "memoryUsedPercent": round(float(row.memoryUsedPercent), 2),
        "diskUsedPercent": round(float(row.diskUsedPercent), 2),
        "networkTxBps": row.networkTxBps,
        "networkRxBps": row.networkRxBps,
    }


async def read_metric_history(db: AsyncSession, source: str, since: datetime, *, compact: bool):
    sample = ServerMetricSampleModel
    scope = (sample.source == source, sample.deleted_at.is_(None), sample.captured_at >= since)
    order = (sample.captured_at, sample.id)
    latest = await db.scalar(select(sample).where(*scope).order_by(*(col.desc() for col in order)).limit(1))
    if latest is None:
        return None, []
    # Select scalar extrema for each chart independently so a short CPU or bandwidth spike survives sampling.
    memory = 100.0 * (sample.memory_total_bytes - sample.memory_available_bytes) / func.nullif(sample.memory_total_bytes, 0)
    disk = 100.0 * (sample.disk_total_bytes - sample.disk_available_bytes) / func.nullif(sample.disk_total_bytes, 0)
    metrics = [
        sample.cpu_percent.label("cpuPercent"),
        func.coalesce(memory, 0).label("memoryUsedPercent"),
        func.coalesce(disk, 0).label("diskUsedPercent"),
        sample.network_tx_bps.label("networkTxBps"),
        sample.network_rx_bps.label("networkRxBps"),
    ]
    end = metric_json(latest)
    last = {key: end[key] for key in ("capturedAt", *(col.name for col in metrics))} if compact else end
    first = (
        await db.execute(select(sample.id, sample.captured_at.label("capturedAt"), *metrics).where(*scope, sample.captured_at <= latest.captured_at).order_by(*order).limit(1))
    ).one_or_none()
    if first is None or first.id == latest.id:
        return latest, [last]
    # SQLite stores these UTC timestamps without tzinfo and extracts epoch rounded to whole seconds.
    first_at = first.capturedAt if first.capturedAt.tzinfo else first.capturedAt.replace(tzinfo=timezone.utc)
    last_at = latest.captured_at if latest.captured_at.tzinfo else latest.captured_at.replace(tzinfo=timezone.utc)
    start_epoch = math.floor(first_at.timestamp())
    width = max(1, math.ceil((last_at.timestamp() - start_epoch + 1) / (MAX_POINTS - 2)))
    bucket = func.floor((extract("epoch", sample.captured_at) - start_epoch) / width)
    middle = (*scope, sample.id.not_in((first.id, latest.id)), sample.captured_at <= latest.captured_at)
    if compact:
        peaks = select(func.max(sample.captured_at).label("capturedAt"), *(func.max(col).label(col.name) for col in metrics)).where(*middle).group_by(bucket).order_by(bucket)
        return latest, [_chart_point(first), *(_chart_point(row) for row in await db.execute(peaks)), last]
    # Legacy clients still receive every field of each selected sample, including container and workload snapshots.
    ranked = select(sample.id, func.row_number().over(partition_by=bucket, order_by=(sample.captured_at.desc(), sample.id.desc())).label("rank")).where(*middle).subquery()
    ids = select(ranked.c.id).where(ranked.c.rank == 1).union_all(select(literal(first.id)))
    rows = await db.scalars(select(sample).where(sample.id.in_(ids)).order_by(*order))
    return latest, [*(metric_json(row) for row in rows), last]
