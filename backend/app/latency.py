"""Latency percentiles shared by request logs and worker monitoring."""

from collections.abc import Sequence
from math import ceil


def p95_of_sorted(values: Sequence[float]) -> float:
    """Nearest-rank P95 of ascending samples, matching the browser performance panel."""
    return values[ceil(len(values) * 0.95) - 1] if values else 0
