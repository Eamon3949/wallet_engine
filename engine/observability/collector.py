"""Metric collection for the observability dashboard.

The collector samples the engine's live state on a fixed interval and writes
one row per sample into the ledger's ``metric_samples`` and ``chain_samples``
tables. The dashboard reads those tables, so the browser view and the stored
history always agree.

Example:
    >>> from engine.orchestrator.config import default_config
    >>> from engine.orchestrator.runner import EngineRunner
    >>> runner = EngineRunner(default_config(), rounds=1)
    >>> collector = MetricsCollector(runner, interval_seconds=5)
    >>> collector.collect()
    True
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ..funded_ledger.ledger import Ledger


@dataclass
class MetricsCollector:
    """Periodically samples engine state into the ledger.

    Args:
        runner: The running engine whose state is sampled.
        interval_seconds: Seconds between samples.
        ledger: Ledger override, mainly for tests.
    """

    runner: Any
    interval_seconds: float = 10.0
    ledger: Ledger | None = None
    _thread: threading.Thread | None = field(default=None, repr=False)
    _stop: threading.Event = field(default_factory=threading.Event, repr=False)
    _last_sample: tuple[float, int] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.ledger is None:
            self.ledger = self.runner.ledger

    # -- sampling ---------------------------------------------------------

    def collect(self) -> bool:
        """Take one sample and persist it.

        Returns:
            ``True`` when the sample was written.
        """
        summary = self.runner.summary
        rates = self._collect_rates()
        health = self._collect_health()
        chain_rows = self._collect_chain_rows(rates, health)
        latency = self._average_latency(health)

        # Throughput is measured against the previous sample, so the first
        # sample reports zero instead of a meaningless spike caused by the
        # near-zero elapsed time since start-up.
        now = time.time()
        previous = self._last_sample
        if previous is None:
            throughput = 0.0
        else:
            interval = max(1e-6, now - previous[0])
            throughput = (summary.probes - previous[1]) / interval
        self._last_sample = (now, summary.probes)

        try:
            self.ledger.record_metrics(
                run_id=summary.run_id,
                phrases=summary.phrases,
                addresses=summary.addresses,
                probes=summary.probes,
                hits=summary.hits,
                errors=summary.errors,
                throughput=throughput,
                latency_ms=latency,
                rates=rates,
                health=health,
                chain_rows=chain_rows,
            )
        except Exception:
            return False
        return True

    def _collect_rates(self) -> dict[str, Any]:
        rates: dict[str, Any] = {}
        for chain, prober in getattr(self.runner, "_probers", {}).items():
            controller = prober.pool.controller
            stats = controller.stats()
            stats["chain"] = chain
            rates[chain] = stats
        return rates

    def _collect_health(self) -> dict[str, Any]:
        try:
            return self.runner.endpoint_health()
        except Exception:
            return {}

    def _collect_chain_rows(
        self, rates: dict[str, Any], health: dict[str, Any]
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for chain, prober in getattr(self.runner, "_probers", {}).items():
            endpoints = health.get(chain) or []
            requests_made = sum(int(e.get("total_requests", 0)) for e in endpoints)
            errors_made = sum(int(e.get("total_errors", 0)) for e in endpoints)
            latency = (
                sum(float(e.get("avg_latency_ms", 0.0)) for e in endpoints) / len(endpoints)
                if endpoints
                else 0.0
            )
            error_rate = (errors_made / requests_made) if requests_made else 0.0
            rows.append(
                {
                    "chain": chain,
                    "probes": requests_made,
                    "hits": 0,
                    "errors": errors_made,
                    "rate": float(rates.get(chain, {}).get("rate", 0.0)),
                    "latency_ms": latency,
                    "error_rate": error_rate,
                }
            )
        return rows

    @staticmethod
    def _average_latency(health: dict[str, Any]) -> float:
        latencies = [
            float(endpoint.get("avg_latency_ms", 0.0))
            for endpoints in health.values()
            for endpoint in endpoints
        ]
        return sum(latencies) / len(latencies) if latencies else 0.0

    # -- scheduling -------------------------------------------------------

    def start(self) -> threading.Thread:
        """Start the background sampling thread."""
        if self._thread is not None and self._thread.is_alive():
            return self._thread
        self._stop.clear()

        def _loop() -> None:
            while not self._stop.is_set():
                if self._stop.wait(self.interval_seconds):
                    break
                try:
                    self.collect()
                except Exception:
                    pass

        self._thread = threading.Thread(target=_loop, name="metrics", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the background sampling thread."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None
