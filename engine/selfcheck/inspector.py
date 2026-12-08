"""Hourly self-inspection of engine progress and health.

The inspector runs on a fixed interval inside the resident loop. Each pass
performs three things:

1. **Progress snapshot** — captures the ledger counters, per-chain hit
   breakdown, endpoint health and the current adaptive request rates.
2. **Liveness check** — verifies that the scan is actually making progress:
   phrases, addresses and probe counters must have advanced since the
   previous snapshot.
3. **Health verdict** — classifies the engine into ``healthy``,
   ``degraded`` or ``stalled`` and writes the verdict to a rolling JSON
   report so the state is inspectable at any time.

Example:
    >>> from engine.orchestrator.config import default_config
    >>> from engine.orchestrator.runner import EngineRunner
    >>> from engine.selfcheck.inspector import ProgressInspector
    >>> config = default_config()
    >>> runner = EngineRunner(config, rounds=1)
    >>> inspector = ProgressInspector(config, runner)
    >>> report = inspector.inspect()
    >>> report["verdict"] in {"healthy", "degraded", "stalled"}
    True
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..alerting.reporter import Reporter, _configure_console_encoding
from ..funded_ledger.ledger import Ledger
from ..orchestrator.config import EngineConfig

#: Verdict emitted when the engine is advancing normally.
VERDICT_HEALTHY = "healthy"
#: Verdict emitted when progress slowed but continues.
VERDICT_DEGRADED = "degraded"
#: Verdict emitted when no progress was made during the interval.
VERDICT_STALLED = "stalled"

#: Minimum number of probes required during an interval to count as progress.
MIN_PROGRESS_PROBES = 1

#: Maximum number of historical self-check reports retained on disk.
MAX_REPORT_HISTORY = 168


@dataclass
class SelfCheckReport:
    """Result of one self-inspection pass.

    Attributes:
        timestamp: Unix timestamp of the inspection.
        verdict: ``healthy``, ``degraded`` or ``stalled``.
        reasons: Human-readable explanations for the verdict.
        counters: Ledger and run counters at inspection time.
        progress: Delta counters since the previous inspection.
        endpoint_health: Per-chain endpoint statistics.
        rates: Current adaptive request rate per chain.
        checks: Individual named check outcomes.
    """

    timestamp: float
    verdict: str
    reasons: list[str]
    counters: dict[str, Any]
    progress: dict[str, Any]
    endpoint_health: dict[str, Any]
    rates: dict[str, Any]
    checks: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable representation."""
        return {
            "timestamp": self.timestamp,
            "timestamp_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self.timestamp)),
            "verdict": self.verdict,
            "reasons": list(self.reasons),
            "counters": self.counters,
            "progress": self.progress,
            "endpoint_health": self.endpoint_health,
            "rates": self.rates,
            "checks": self.checks,
        }


class ProgressInspector:
    """Performs hourly self-inspection passes over a running engine.

    Args:
        config: Engine configuration; ``database_path`` and ``export_dir``
            determine where the reports are written.
        runner: The running :class:`~engine.orchestrator.runner.EngineRunner`
            whose state is inspected.
        ledger: Optional ledger override, mainly for tests.
        reporter: Optional reporter override, mainly for tests.
        interval_seconds: Seconds between inspections.
    """

    def __init__(
        self,
        config: EngineConfig,
        runner: Any,
        ledger: Ledger | None = None,
        reporter: Reporter | None = None,
        interval_seconds: float = 3600.0,
    ) -> None:
        self.config = config
        self.runner = runner
        self.ledger = ledger if ledger is not None else runner.ledger
        self.reporter = reporter if reporter is not None else runner.reporter
        self.interval_seconds = interval_seconds
        self._lock = threading.RLock()
        self._previous: dict[str, float] | None = None
        self._previous_at: float | None = None
        self._reports: list[SelfCheckReport] = []
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

        self.report_dir = Path(config.export_dir).parent / "selfcheck"
        self.report_dir.mkdir(parents=True, exist_ok=True)
        self.latest_path = self.report_dir / "latest.json"
        self.history_path = self.report_dir / "history.jsonl"

    # -- inspection -------------------------------------------------------

    def inspect(self) -> SelfCheckReport:
        """Run one self-inspection pass and persist the result.

        Returns:
            The :class:`SelfCheckReport` produced by this pass.
        """
        now = time.time()
        counters = self._collect_counters()
        progress = self._compute_progress(counters, now)
        endpoint_health = self._collect_endpoint_health()
        rates = self._collect_rates()
        checks, reasons = self._evaluate(counters, progress, endpoint_health, rates)

        verdict = VERDICT_HEALTHY
        if not checks.get("progress_made", False):
            verdict = VERDICT_STALLED
        elif not checks.get("endpoints_healthy", False) or checks.get("error_rate_high", False):
            verdict = VERDICT_DEGRADED

        report = SelfCheckReport(
            timestamp=now,
            verdict=verdict,
            reasons=reasons,
            counters=counters,
            progress=progress,
            endpoint_health=endpoint_health,
            rates=rates,
            checks=checks,
        )

        with self._lock:
            self._reports.append(report)
            self._previous = counters
            self._previous_at = now

        self._persist(report)
        self._announce(report)
        return report

    def _collect_counters(self) -> dict[str, float]:
        summary = self.runner.summary
        stats = self.ledger.stats()
        latest = self.ledger.latest_run() or {}
        # When the inspector runs standalone (no live engine), fall back to the
        # counters persisted by the last completed run.
        use_run = summary.probes == 0 and latest.get("probes")
        return {
            "phrases": float(summary.phrases or (latest.get("phrases") if use_run else 0) or 0),
            "addresses": float(summary.addresses or (latest.get("addresses") if use_run else 0) or 0),
            "probes": float(summary.probes or (latest.get("probes") if use_run else 0) or 0),
            "hits": float(summary.hits or (latest.get("hits") if use_run else 0) or 0),
            "errors": float(summary.errors),
            "ledger_phrases": float(stats.phrases),
            "ledger_addresses": float(stats.addresses),
            "ledger_funded": float(stats.funded_wallets),
            "ledger_runs": float(stats.runs),
        }

    def _compute_progress(self, counters: dict[str, float], now: float) -> dict[str, Any]:
        with self._lock:
            previous = dict(self._previous) if self._previous else None
            previous_at = self._previous_at
        if previous is None:
            return {
                "first_pass": True,
                "interval_seconds": 0.0,
                "phrases": 0,
                "addresses": 0,
                "probes": 0,
                "hits": 0,
                "errors": 0,
            }
        interval = now - (previous_at or now)
        delta = {key: counters.get(key, 0.0) - previous.get(key, 0.0) for key in counters}
        delta["first_pass"] = False
        delta["interval_seconds"] = round(interval, 2)
        delta["probes_per_second"] = round(delta.get("probes", 0.0) / interval, 3) if interval > 0 else 0.0
        delta["phrases_per_hour"] = round(delta.get("phrases", 0.0) / interval * 3600, 2) if interval > 0 else 0.0
        return delta

    def _collect_endpoint_health(self) -> dict[str, Any]:
        try:
            return self.runner.endpoint_health()
        except Exception:
            return {}

    def _collect_rates(self) -> dict[str, Any]:
        rates: dict[str, Any] = {}
        for chain, prober in getattr(self.runner, "_probers", {}).items():
            controller = prober.pool.controller
            rates[chain] = controller.stats()
        return rates

    def _evaluate(
        self,
        counters: dict[str, float],
        progress: dict[str, Any],
        endpoint_health: dict[str, Any],
        rates: dict[str, Any],
    ) -> tuple[dict[str, Any], list[str]]:
        checks: dict[str, Any] = {}
        reasons: list[str] = []

        if progress.get("first_pass"):
            checks["progress_made"] = True
            checks["endpoints_healthy"] = True
            checks["error_rate_high"] = False
            reasons.append("首次自检，建立基线快照")
            return checks, reasons

        made = progress.get("probes", 0) >= MIN_PROGRESS_PROBES or progress.get("phrases", 0) >= 1
        checks["progress_made"] = made
        if not made:
            reasons.append(
                f"过去 {progress.get('interval_seconds', 0):.0f} 秒内无新增探测（phrases=0, probes=0），引擎停滞"
            )

        unhealthy: list[str] = []
        high_errors: list[str] = []
        for chain, endpoints in (endpoint_health or {}).items():
            for endpoint in endpoints:
                if not endpoint.get("enabled", True):
                    unhealthy.append(f"{chain}:{endpoint.get('url')}")
                if endpoint.get("error_rate", 0.0) > 0.5 and endpoint.get("total_requests", 0) >= 10:
                    high_errors.append(f"{chain}:{endpoint.get('url')}({endpoint['error_rate']:.0%})")
        checks["endpoints_healthy"] = not unhealthy
        checks["error_rate_high"] = bool(high_errors)
        if unhealthy:
            reasons.append("已熔断端点：" + ", ".join(unhealthy))
        if high_errors:
            reasons.append("高错误率端点：" + ", ".join(high_errors))

        if made and progress.get("probes", 0) > 0:
            reasons.append(
                f"过去 {progress.get('interval_seconds', 0):.0f} 秒新增 "
                f"{progress.get('probes', 0):.0f} 次探测"
                f"（{progress.get('probes_per_second', 0):.2f}/s），"
                f"新增命中 {progress.get('hits', 0):.0f}"
            )
        if counters.get("hits", 0) > 0:
            reasons.append(f"累计命中余额钱包 {counters['hits']:.0f} 个")
        return checks, reasons

    # -- persistence ------------------------------------------------------

    def _persist(self, report: SelfCheckReport) -> None:
        payload = json.dumps(report.as_dict(), indent=2, ensure_ascii=False)
        try:
            self.latest_path.write_text(payload, encoding="utf-8")
            with self.history_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(report.as_dict(), ensure_ascii=False) + "\n")
            self._trim_history()
        except OSError:
            pass

    def _trim_history(self) -> None:
        try:
            lines = self.history_path.read_text(encoding="utf-8").splitlines()
            if len(lines) > MAX_REPORT_HISTORY:
                self.history_path.write_text("\n".join(lines[-MAX_REPORT_HISTORY:]) + "\n", encoding="utf-8")
        except OSError:
            pass

    def _announce(self, report: SelfCheckReport) -> None:
        _configure_console_encoding()
        lines = [
            f"[selfcheck] {time.strftime('%Y-%m-%d %H:%M:%S')}  verdict={report.verdict}",
            f"[selfcheck] phrases={report.counters['phrases']:.0f} "
            f"addresses={report.counters['addresses']:.0f} "
            f"probes={report.counters['probes']:.0f} "
            f"hits={report.counters['hits']:.0f}",
        ]
        if not report.progress.get("first_pass"):
            lines.append(
                f"[selfcheck] 本周期新增 phrases={report.progress.get('phrases', 0):.0f} "
                f"addresses={report.progress.get('addresses', 0):.0f} "
                f"probes={report.progress.get('probes', 0):.0f} "
                f"hits={report.progress.get('hits', 0):.0f} "
                f"速率={report.progress.get('probes_per_second', 0):.2f}/s"
            )
        for reason in report.reasons:
            lines.append(f"[selfcheck] - {reason}")
        lines.append(f"[selfcheck] 报告: {self.latest_path}")
        for line in lines:
            self.reporter.stream.write(line + "\n")
        self.reporter.stream.flush()

    # -- scheduling -------------------------------------------------------

    def start(self) -> threading.Thread:
        """Start the background inspection thread."""
        if self._thread is not None and self._thread.is_alive():
            return self._thread
        self._stop.clear()

        def _loop() -> None:
            while not self._stop.is_set():
                if self._stop.wait(self.interval_seconds):
                    break
                try:
                    self.inspect()
                except Exception as exc:
                    self.reporter.report_error(f"self-check failed: {exc}")

        self._thread = threading.Thread(target=_loop, name="selfcheck", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the background inspection thread."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None

    # -- reporting API ----------------------------------------------------

    def history(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Return the in-memory inspection history."""
        with self._lock:
            reports = list(self._reports)
        if limit:
            reports = reports[-limit:]
        return [report.as_dict() for report in reports]

    def latest(self) -> dict[str, Any] | None:
        """Return the most recent inspection report as a dictionary."""
        with self._lock:
            if not self._reports:
                return None
            return self._reports[-1].as_dict()
