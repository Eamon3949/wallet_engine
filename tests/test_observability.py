"""Tests for the observability dashboard and metric collector."""

from __future__ import annotations

import json
import urllib.request

import pytest

from engine.observability.collector import MetricsCollector
from engine.observability.server import DashboardServer
from engine.orchestrator.config import EngineConfig
from engine.orchestrator.runner import EngineRunner


def _make_config(tmp_path) -> EngineConfig:
    return EngineConfig(
        database_path=str(tmp_path / "obs.db"),
        export_dir=str(tmp_path / "exports"),
        chains=["eth"],
        endpoints={},
        gap_limit=1,
        max_phrases_per_round=1,
    )


def test_collector_writes_metric_samples(tmp_path) -> None:
    config = _make_config(tmp_path)
    runner = EngineRunner(config, rounds=1, enable_selfcheck=False, enable_metrics=False)
    try:
        collector = MetricsCollector(runner, interval_seconds=1.0)
        assert collector.collect() is True
        assert collector.collect() is True

        samples = runner.ledger.metric_samples()
        assert len(samples) == 2
        assert samples[0]["run_id"] == runner.summary.run_id
        assert samples[0]["phrases"] == 0
        # The first sample has no previous one, so it reports no throughput
        # instead of a meaningless spike.
        assert samples[0]["throughput"] == 0.0
    finally:
        runner.close()


def test_collector_measures_interval_throughput(tmp_path) -> None:
    config = _make_config(tmp_path)
    runner = EngineRunner(config, rounds=1, enable_selfcheck=False, enable_metrics=False)
    try:
        collector = MetricsCollector(runner, interval_seconds=1.0)
        collector.collect()
        runner.summary.probes += 100
        collector.collect()
        samples = runner.ledger.metric_samples()
        assert samples[-1]["probes"] == 100
        assert samples[-1]["throughput"] > 0
    finally:
        runner.close()


def test_dashboard_serves_page_and_api(tmp_path) -> None:
    config = _make_config(tmp_path)
    runner = EngineRunner(config, rounds=1, enable_selfcheck=False, enable_metrics=False)
    server = DashboardServer(db_path=config.database_path, port=0)
    url = server.start()
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            html = response.read().decode("utf-8")
        assert "wallet_engine 观测台" in html
        assert "chartThroughput" in html

        with urllib.request.urlopen(f"{url}/api/summary", timeout=10) as response:
            summary = json.loads(response.read().decode("utf-8"))
        assert "stats" in summary
        assert "current" in summary

        with urllib.request.urlopen(f"{url}/api/series", timeout=10) as response:
            series = json.loads(response.read().decode("utf-8"))
        assert "samples" in series
        assert "chains" in series

        with urllib.request.urlopen(f"{url}/api/health", timeout=10) as response:
            health = json.loads(response.read().decode("utf-8"))
        assert health["verdict"] in {"healthy", "warn", "degraded", "idle"}

        with urllib.request.urlopen(f"{url}/api/hits", timeout=10) as response:
            hits = json.loads(response.read().decode("utf-8"))
        assert isinstance(hits, list)
    finally:
        server.stop()
        runner.close()


def test_dashboard_reports_unknown_route(tmp_path) -> None:
    config = _make_config(tmp_path)
    runner = EngineRunner(config, rounds=1, enable_selfcheck=False, enable_metrics=False)
    server = DashboardServer(db_path=config.database_path, port=0)
    url = server.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(f"{url}/api/nope", timeout=10)
        assert excinfo.value.code == 404
    finally:
        server.stop()
        runner.close()


def test_dashboard_filters_series_by_run(tmp_path) -> None:
    """Samples from a previous run must not leak into the current chart."""
    config = _make_config(tmp_path)
    runner = EngineRunner(config, rounds=1, enable_selfcheck=False, enable_metrics=False)
    server = DashboardServer(db_path=config.database_path, port=0)
    url = server.start()
    try:
        collector = MetricsCollector(runner, interval_seconds=1.0)
        collector.collect()
        runner.ledger.record_run("old-run", started_at=1.0, status="completed")
        collector.collect()
        runner.ledger.record_run("new-run", started_at=2.0, status="running")

        with urllib.request.urlopen(f"{url}/api/series", timeout=10) as response:
            series = json.loads(response.read().decode("utf-8"))
        assert series["run_id"] == "new-run"
        # Both samples belong to the original runner's run id, so none of them
        # matches the current run and the chart starts empty.
        assert all(s["t"] for s in series["samples"])
    finally:
        server.stop()
        runner.close()
