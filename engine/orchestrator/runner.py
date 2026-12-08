"""Resident orchestration loop.

The orchestrator ties the pieces together:

``generate phrase -> derive addresses -> probe balances -> record hits``

It runs continuously until interrupted, applies the configured word-count mix,
keeps an adaptive request rate per chain, persists every hit to SQLite and
CSV, and shuts down cleanly on ``SIGINT``.

Example:
    >>> from engine.orchestrator.config import default_config
    >>> from engine.orchestrator.runner import EngineRunner
    >>> runner = EngineRunner(default_config(), rounds=1)
    >>> summary = runner.run_once()
    >>> summary["probes"] >= 0
    True
"""

from __future__ import annotations

import concurrent.futures
import signal
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from ..alerting.reporter import Reporter
from ..balance_probe.probers import (
    DEFAULT_ERC20_TOKENS,
    DEFAULT_SPL_MINTS,
    DEFAULT_TRC20_TOKENS,
    BtcProber,
    EthProber,
    SolProber,
    TronProber,
)
from ..balance_probe.transport import EndpointPool
from ..funded_ledger.ledger import Ledger
from ..hd_derive.deriver import DerivedAddress, HDDeriver
from ..mnemonic_core.generator import MnemonicGenerator
from ..observability.collector import MetricsCollector
from ..selfcheck.inspector import ProgressInspector
from .config import EngineConfig


@dataclass
class RunSummary:
    """Counters collected during a run."""

    run_id: str = ""
    phrases: int = 0
    addresses: int = 0
    probes: int = 0
    hits: int = 0
    errors: int = 0
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable representation."""
        return {
            "run_id": self.run_id,
            "phrases": self.phrases,
            "addresses": self.addresses,
            "probes": self.probes,
            "hits": self.hits,
            "errors": self.errors,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "elapsed": (self.ended_at or time.time()) - self.started_at,
        }


class EngineRunner:
    """Runs the collision engine against the configured chains.

    Args:
        config: Engine configuration.
        rounds: Number of rounds to execute; ``0`` means run until stopped.
        reporter: Optional reporter override, mainly for tests.
        ledger: Optional ledger override, mainly for tests.
    """

    def __init__(
        self,
        config: EngineConfig,
        rounds: int = 0,
        reporter: Reporter | None = None,
        ledger: Ledger | None = None,
        selfcheck_interval: float = 3600.0,
        enable_selfcheck: bool = True,
        metrics_interval: float = 10.0,
        enable_metrics: bool = True,
    ) -> None:
        self.config = config
        self.rounds = rounds
        self.generator = MnemonicGenerator()
        self.deriver = HDDeriver(passphrase=config.passphrase)
        self.ledger = ledger or Ledger(config.database_path)
        self.reporter = reporter or Reporter(export_dir=config.export_dir)
        self.stop_event = threading.Event()
        self.summary = RunSummary(run_id=uuid.uuid4().hex[:12])
        self._probers = self._build_probers()
        self.inspector: ProgressInspector | None = None
        if enable_selfcheck:
            self.inspector = ProgressInspector(
                config,
                self,
                ledger=self.ledger,
                reporter=self.reporter,
                interval_seconds=selfcheck_interval,
            )
        self.collector: MetricsCollector | None = None
        if enable_metrics:
            self.collector = MetricsCollector(
                self,
                interval_seconds=metrics_interval,
                ledger=self.ledger,
            )

    # -- setup ------------------------------------------------------------

    def _build_probers(self) -> dict[str, Any]:
        probers: dict[str, Any] = {}
        for chain in self.config.chains:
            endpoints = self.config.endpoints.get(chain) or []
            if not endpoints:
                continue
            pool = EndpointPool(
                chain,
                endpoints,
                base_rps=self.config.rates.get(chain, 5.0),
            )
            workers = self.config.workers.get(chain, 8)
            if chain == "btc":
                probers[chain] = BtcProber(pool, workers=workers)
            elif chain == "eth":
                probers[chain] = EthProber(
                    pool,
                    tokens=self.config.erc20_tokens or DEFAULT_ERC20_TOKENS,
                    batch_size=self.config.batch_sizes.get("eth", 400),
                    workers=workers,
                )
            elif chain == "tron":
                probers[chain] = TronProber(
                    pool,
                    trc20_tokens=self.config.trc20_tokens or DEFAULT_TRC20_TOKENS,
                    workers=workers,
                )
            elif chain == "sol":
                probers[chain] = SolProber(
                    pool,
                    mints=self.config.spl_mints or DEFAULT_SPL_MINTS,
                    batch_size=self.config.batch_sizes.get("sol", 100),
                    workers=workers,
                )
            # Open the TLS connections before the first real batch so the
            # handshake cost is not paid inside a measured round.
            try:
                probers[chain].warmup()
            except Exception:
                pass
        return probers

    def install_signal_handlers(self) -> None:
        """Arrange for ``SIGINT`` and ``SIGTERM`` to stop the loop cleanly."""

        def _handler(signum: int, frame: Any) -> None:
            self.reporter.report_status({"status": "stopping"})
            self.stop_event.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _handler)
            except (ValueError, OSError):
                # Signal handlers can only be installed on the main thread.
                pass

    # -- main loop --------------------------------------------------------

    def run(self) -> RunSummary:
        """Run the engine until the round budget is exhausted or it is stopped."""
        self.install_signal_handlers()
        self.ledger.record_run(self.summary.run_id, self.summary.started_at)
        completed_rounds = 0

        if self.inspector is not None:
            self.inspector.inspect()
            self.inspector.start()
        if self.collector is not None:
            self.collector.collect()
            self.collector.start()

        try:
            while not self.stop_event.is_set():
                self.run_once()
                completed_rounds += 1
                if self.rounds and completed_rounds >= self.rounds:
                    break
                if self.config.scan_interval_seconds > 0:
                    self.stop_event.wait(self.config.scan_interval_seconds)
        finally:
            if self.collector is not None:
                self.collector.collect()
                self.collector.stop()
            if self.inspector is not None:
                self.inspector.stop()
            self.summary.ended_at = time.time()
            self.ledger.finish_run(
                self.summary.run_id,
                phrases=self.summary.phrases,
                addresses=self.summary.addresses,
                probes=self.summary.probes,
                hits=self.summary.hits,
                status="stopped" if self.stop_event.is_set() else "completed",
            )
        return self.summary

    def run_once(self) -> RunSummary:
        """Execute one generation, derivation and probing round."""
        mix = self.config.word_mix
        total = max(1, self.config.max_phrases_per_round)
        phrases = self.generator.generate_mixed(mix, total)

        for phrase, word_count in phrases:
            if self.stop_event.is_set():
                break
            self._process_phrase(phrase, word_count)

        self.reporter.report_status(
            {
                "phrases": self.summary.phrases,
                "addresses": self.summary.addresses,
                "probes": self.summary.probes,
                "hits": self.summary.hits,
                "rate": self._actual_throughput(),
                "elapsed": time.time() - self.summary.started_at,
            }
        )
        return self.summary

    # -- per-phrase work --------------------------------------------------

    def _process_phrase(self, phrase: str, word_count: int) -> None:
        phrase_id = self.generator.phrase_hash(phrase)
        metrics = self.generator.metrics(phrase)
        self.ledger.record_phrase(
            phrase_id=phrase_id,
            phrase=phrase,
            word_count=word_count,
            entropy_sha256=metrics.entropy_sha256,
            metrics=metrics.as_dict(),
            source="csprng",
        )
        self.summary.phrases += 1

        derived = self.deriver.derive_all(
            phrase,
            gap_limit=self.config.gap_limit,
            chains=self.config.chains,
            btc_purposes=self.config.btc_purposes,
        )
        self.summary.addresses += len(derived)
        self.ledger.record_addresses(
            [(d.address, d.chain, d.script_type, d.path, phrase_id) for d in derived]
        )

        by_chain: dict[str, list[DerivedAddress]] = {}
        for item in derived:
            by_chain.setdefault(item.chain, []).append(item)

        # Chains are probed concurrently: a slow chain no longer holds the
        # others back, so the round's wall-clock time is the slowest chain
        # rather than the sum of all of them.
        tasks = []
        for chain, items in by_chain.items():
            if self.stop_event.is_set():
                break
            prober = self._probers.get(chain)
            if prober is None:
                continue
            addresses = [d.address for d in items]
            tasks.append(
                (chain, prober, addresses, items, phrase_id, phrase)
            )

        if tasks:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=len(tasks), thread_name_prefix="chain"
            ) as executor:
                futures = [
                    executor.submit(
                        self._probe_chain, chain, prober, addresses, items, phrase_id, phrase
                    )
                    for chain, prober, addresses, items, phrase_id, phrase in tasks
                ]
                for future in concurrent.futures.as_completed(futures):
                    try:
                        future.result()
                    except Exception as exc:
                        self.summary.errors += 1
                        self.reporter.report_error(f"chain probe crashed: {exc}")

    def _probe_chain(
        self,
        chain: str,
        prober: Any,
        addresses: Sequence[str],
        derived: Sequence[DerivedAddress],
        phrase_id: str,
        phrase: str,
    ) -> None:
        try:
            hits = prober.probe(addresses)
        except Exception as exc:
            # A failing chain must not abort the remaining chains: the failure
            # is recorded and the next chain continues.
            self.summary.errors += 1
            self.reporter.report_error(f"{chain} probe failed: {exc}")
            try:
                prober.pool.controller.observe(2000.0, False)
                prober.pool.apply_controller()
            except Exception:
                pass
            return

        self.summary.probes += len(addresses)
        now = time.time()
        self.ledger.mark_addresses_probed([(now, d.address, d.chain) for d in derived])

        by_address = {d.address: d for d in derived}
        for hit in hits:
            meta = by_address.get(hit.address)
            inserted = self.ledger.record_hit(
                phrase_id=phrase_id,
                address=hit.address,
                chain=hit.chain,
                asset=hit.asset,
                amount=hit.amount,
                decimals=hit.decimals,
                normalized=hit.normalized,
                path=meta.path if meta else None,
                script_type=meta.script_type if meta else None,
                source="csprng",
            )
            if not inserted:
                continue
            self.summary.hits += 1
            self.reporter.report_hit(
                {
                    "found_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "chain": hit.chain,
                    "address": hit.address,
                    "asset": hit.asset,
                    "amount": hit.amount,
                    "decimals": hit.decimals,
                    "normalized": hit.normalized,
                    "path": meta.path if meta else "",
                    "script_type": meta.script_type if meta else "",
                    "phrase": phrase,
                    "word_count": len(phrase.split()),
                }
            )

    def _current_rate(self) -> float:
        """Return the aggregate current request rate across all chains."""
        total = 0.0
        for prober in self._probers.values():
            total += prober.pool.controller.rate
        return total

    def _actual_throughput(self) -> float:
        """Return the measured probes-per-second since the run started."""
        elapsed = time.time() - self.summary.started_at
        if elapsed <= 0:
            return 0.0
        return self.summary.probes / elapsed

    def endpoint_health(self) -> dict[str, list[dict[str, Any]]]:
        """Return per-chain endpoint health snapshots."""
        return {chain: prober.pool.snapshot() for chain, prober in self._probers.items()}

    def close(self) -> None:
        """Release the ledger connection."""
        self.ledger.close()
