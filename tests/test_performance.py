"""Tests for the performance-oriented transport behaviour."""

from __future__ import annotations

import time

import pytest

from engine.balance_probe.private_endpoints import merge_endpoints, private_endpoints
from engine.balance_probe.transport import (
    AdaptiveRateController,
    EndpointPool,
    TokenBucket,
)


def test_token_bucket_allows_a_burst() -> None:
    """A parallel pool must not be throttled into a trickle."""
    bucket = TokenBucket(rate=2.0, capacity=8.0)
    start = time.monotonic()
    for _ in range(8):
        bucket.acquire()
    # Eight tokens are available immediately at a fill rate of two per
    # second, so this must not take four seconds.
    assert time.monotonic() - start < 1.0


def test_token_bucket_refills_over_time() -> None:
    bucket = TokenBucket(rate=20.0, capacity=1.0)
    bucket.acquire()
    bucket.acquire()
    start = time.monotonic()
    bucket.acquire()
    assert time.monotonic() - start >= 0.03


def test_endpoint_pool_round_robin_spreads_load() -> None:
    """Round-robin must touch every healthy endpoint."""
    pool = EndpointPool(
        "eth",
        [
            {"url": "https://a.example/api", "weight": 10},
            {"url": "https://b.example/api", "weight": 1},
            {"url": "https://c.example/api", "weight": 1},
        ],
    )
    picked = {pool.pick_round_robin()["url"] for _ in range(9)}
    assert len(picked) == 3


def test_endpoint_pool_weighted_pick_favours_heavy_endpoint() -> None:
    pool = EndpointPool(
        "eth",
        [
            {"url": "https://heavy.example/api", "weight": 9},
            {"url": "https://light.example/api", "weight": 1},
        ],
    )
    counts: dict[str, int] = {}
    for _ in range(100):
        url = pool.pick()["url"]
        counts[url] = counts.get(url, 0) + 1
    assert counts["https://heavy.example/api"] > counts["https://light.example/api"]


def test_throttled_endpoint_is_skipped() -> None:
    pool = EndpointPool(
        "eth",
        [
            {"url": "https://a.example/api", "weight": 1},
            {"url": "https://b.example/api", "weight": 1},
        ],
    )
    pool.mark_throttled("https://a.example/api", seconds=60, reason="HTTP 429")
    picked = {pool.pick_round_robin()["url"] for _ in range(6)}
    assert picked == {"https://b.example/api"}


def test_endpoint_stats_report_throttle_state() -> None:
    pool = EndpointPool("eth", [{"url": "https://a.example/api", "weight": 1}])
    assert pool.snapshot()[0]["throttled"] is False
    pool.mark_throttled("https://a.example/api", seconds=60, reason="quota exceeded")
    snapshot = pool.snapshot()[0]
    assert snapshot["throttled"] is True
    assert "quota" in snapshot["throttle_reason"]


def test_per_endpoint_rate_is_independent() -> None:
    """Each endpoint owns its own token bucket and controller."""
    pool = EndpointPool(
        "eth",
        [
            {"url": "https://a.example/api", "weight": 1, "rps": 1.0},
            {"url": "https://b.example/api", "weight": 1, "rps": 50.0},
        ],
    )
    assert pool.bucket("https://a.example/api").rate == pytest.approx(1.0)
    assert pool.bucket("https://b.example/api").rate == pytest.approx(50.0)
    assert pool.endpoint_controller("https://a.example/api") is not pool.endpoint_controller(
        "https://b.example/api"
    )


def test_adaptive_controller_scales_down_on_persistent_errors() -> None:
    controller = AdaptiveRateController(min_rate=1.0, max_rate=100.0, start_rate=20.0, window=8)
    for _ in range(20):
        controller.observe(latency_ms=2000.0, ok=False)
    assert controller.rate < 5.0


def test_private_endpoints_are_read_from_environment(monkeypatch) -> None:
    monkeypatch.setenv("WALLET_ENGINE_ETH_RPC", "https://eth.example/v2/{key}")
    monkeypatch.setenv("WALLET_ENGINE_ETH_KEY", "secret")
    found = private_endpoints()
    assert found["eth"][0]["url"] == "https://eth.example/v2/secret"
    assert found["eth"][0]["private"] is True


def test_private_endpoints_are_merged_first(monkeypatch) -> None:
    monkeypatch.setenv("WALLET_ENGINE_ETH_RPC", "https://private.example/api")
    merged = merge_endpoints(
        {"eth": [{"url": "https://public.example/api", "weight": 1}]},
    )
    assert merged["eth"][0]["url"] == "https://private.example/api"
    assert len(merged["eth"]) == 2


def test_private_endpoints_ignore_missing_key(monkeypatch) -> None:
    monkeypatch.setenv("WALLET_ENGINE_ETH_RPC", "https://eth.example/v2/{key}")
    monkeypatch.delenv("WALLET_ENGINE_ETH_KEY", raising=False)
    assert "eth" not in private_endpoints()


def test_default_chains_exclude_quota_limited_providers() -> None:
    """Bitcoin and Tron public endpoints cannot be scaled, so they are off."""
    from engine.orchestrator.config import DEFAULT_CHAINS

    assert "btc" not in DEFAULT_CHAINS
    assert "tron" not in DEFAULT_CHAINS
    assert "eth" in DEFAULT_CHAINS
    assert "sol" in DEFAULT_CHAINS
