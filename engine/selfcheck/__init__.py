"""Hourly self-inspection of engine progress and health."""

from .inspector import (
    MAX_REPORT_HISTORY,
    MIN_PROGRESS_PROBES,
    VERDICT_DEGRADED,
    VERDICT_HEALTHY,
    VERDICT_STALLED,
    ProgressInspector,
    SelfCheckReport,
)

__all__ = [
    "MAX_REPORT_HISTORY",
    "MIN_PROGRESS_PROBES",
    "VERDICT_DEGRADED",
    "VERDICT_HEALTHY",
    "VERDICT_STALLED",
    "ProgressInspector",
    "SelfCheckReport",
]
