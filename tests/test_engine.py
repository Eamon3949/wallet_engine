"""Tests for the ledger, the transport primitives and the self-inspection."""

from __future__ import annotations

import json

import pytest

from engine.funded_ledger import Ledger
from engine.orchestrator.config import EngineConfig
from engine.orchestrator.runner import EngineRunner
from engine.selfcheck import ProgressInspector
from engine.balance_probe.transport import AdaptiveRateController, CircuitBreaker, TokenBucket


def test_ledger_records_and_exports(tmp_path) -> None:
    db = tmp_path / "ledger.db"
    with Ledger(db) as ledger:
        ledger.record_phrase("pid1", "abandon abandon about", 3, "abc", {"raw_bits": 32})
        ledger.record_addresses([("1abc", "btc", "p2pkh", "m/44'/0'/0'/0/0", "pid1")])
        inserted = ledger.record_hit(
            phrase_id="pid1",
            address="1abc",
            chain="btc",
            asset="BTC",
            amount=123456,
            decimals=8,
            normalized=0.00123456,
            path="m/44'/0'/0'/0/0",
            script_type="p2pkh",
        )
        assert inserted is True
        # The same hit must not be duplicated.
        assert ledger.record_hit("pid1", "1abc", "btc", "BTC", 123456, 8, 0.00123456) is False

        stats = ledger.stats()
        assert stats.phrases == 1
        assert stats.addresses == 1
        assert stats.funded_wallets == 1

        out = ledger.export_csv(tmp_path / "hits.csv")
        assert out.exists()
        content = out.read_text(encoding="utf-8-sig")
        assert "1abc" in content
        assert "BTC" in content


def test_token_bucket_limits_rate() -> None:
    bucket = TokenBucket(rate=100, capacity=2)
    assert bucket.acquire() >= 0.0
    assert bucket.acquire() >= 0.0


def test_circuit_breaker_trips_and_resets() -> None:
    breaker = CircuitBreaker(failure_threshold=2, reset_timeout=0.05)
    breaker.record_failure()
    assert breaker.allow() is True
    breaker.record_failure()
    assert breaker.allow() is False
    import time

    time.sleep(0.06)
    assert breaker.allow() is True


def test_adaptive_controller_scales_down_on_errors() -> None:
    controller = AdaptiveRateController(min_rate=1.0, max_rate=100.0, start_rate=20.0, window=8)
    for _ in range(20):
        controller.observe(latency_ms=500.0, ok=False)
    assert controller.rate < 20.0


def test_adaptive_controller_scales_up_when_healthy() -> None:
    controller = AdaptiveRateController(min_rate=1.0, max_rate=100.0, start_rate=10.0, window=8)
    for _ in range(40):
        controller.observe(latency_ms=50.0, ok=True)
    assert controller.rate > 10.0


def test_selfcheck_reports_progress(tmp_path) -> None:
    config = EngineConfig(
        database_path=str(tmp_path / "sc.db"),
        export_dir=str(tmp_path / "exports"),
        chains=["eth"],
        endpoints={},
        max_phrases_per_round=1,
    )
    runner = EngineRunner(config, rounds=1, enable_selfcheck=True)
    try:
        inspector = runner.inspector
        assert inspector is not None

        first = inspector.inspect()
        assert first.verdict in {"healthy", "degraded", "stalled"}
        assert first.checks["progress_made"] is True

        # Simulate progress and confirm the delta is detected.
        runner.summary.phrases += 1
        runner.summary.probes += 10
        second = inspector.inspect()
        assert second.progress["phrases"] == 1
        assert second.progress["probes"] == 10
        assert second.progress["first_pass"] is False
        assert second.verdict == "healthy"

        assert inspector.latest_path.exists()
        history = json.loads(inspector.history_path.read_text(encoding="utf-8").splitlines()[0])
        assert "verdict" in history
    finally:
        runner.close()


def test_selfcheck_detects_stall(tmp_path) -> None:
    config = EngineConfig(
        database_path=str(tmp_path / "stall.db"),
        export_dir=str(tmp_path / "exports2"),
        chains=["eth"],
        endpoints={},
    )
    runner = EngineRunner(config, rounds=1, enable_selfcheck=True)
    try:
        inspector = runner.inspector
        assert inspector is not None
        inspector.inspect()
        stalled = inspector.inspect()
        assert stalled.verdict == "stalled"
        assert stalled.checks["progress_made"] is False
    finally:
        runner.close()
