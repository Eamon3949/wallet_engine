"""HTTP transport layer with rate limiting, retries and circuit breaking.

The transport is shared by every chain prober. It implements:

* a token-bucket rate limiter per endpoint,
* exponential backoff with jitter on retryable failures,
* a circuit breaker that disables a failing endpoint for a cool-down period,
* an adaptive concurrency controller that shrinks the worker pool when a
  provider starts throttling and grows it again once latency recovers.
"""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence

import requests

#: HTTP status codes that indicate a transient condition worth retrying.
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 522, 524})


class ProbeError(RuntimeError):
    """Raised when a probe request cannot be completed."""

    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class TokenBucket:
    """A thread-safe token bucket used as a per-endpoint rate limiter.

    The bucket starts full so a burst can go out immediately, then refills at
    the configured rate. That keeps a batch of parallel requests from being
    serialised into a trickle while still enforcing the long-term rate.

    Example:
        >>> bucket = TokenBucket(rate=5, capacity=5)
        >>> bucket.acquire()
    """

    def __init__(self, rate: float, capacity: float | None = None) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        self.rate = float(rate)
        # The capacity allows a full burst of parallel work to pass through
        # without waiting; without it a 12-worker pool would be throttled
        # down to the fill rate.
        self.capacity = float(capacity if capacity is not None else max(4.0, rate))
        self._tokens = self.capacity
        self._updated = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self, tokens: float = 1.0) -> float:
        """Consume ``tokens`` from the bucket, blocking until available.

        Returns:
            The number of seconds spent waiting.
        """
        waited = 0.0
        while True:
            with self._lock:
                now = time.monotonic()
                self._tokens = min(self.capacity, self._tokens + (now - self._updated) * self.rate)
                self._updated = now
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return waited
                deficit = tokens - self._tokens
                sleep_for = deficit / self.rate
            time.sleep(sleep_for)
            waited += sleep_for

    def set_rate(self, rate: float) -> None:
        """Change the bucket's fill rate (used by the adaptive controller)."""
        with self._lock:
            self._tokens = min(self._tokens, max(1.0, rate))
            self.rate = max(0.01, float(rate))


@dataclass
class EndpointStats:
    """Rolling health statistics for a single endpoint."""

    url: str
    weight: int = 1
    total_requests: int = 0
    total_errors: int = 0
    consecutive_errors: int = 0
    total_latency_ms: float = 0.0
    open_until: float = 0.0
    enabled: bool = True
    #: Unix timestamp until which the endpoint is known to be throttled.
    throttled_until: float = 0.0
    #: Human-readable reason for the current throttle, if any.
    throttle_reason: str = ""

    @property
    def avg_latency_ms(self) -> float:
        """Mean latency across all requests issued to this endpoint."""
        if not self.total_requests:
            return 0.0
        return self.total_latency_ms / self.total_requests

    @property
    def error_rate(self) -> float:
        """Fraction of requests that failed."""
        if not self.total_requests:
            return 0.0
        return self.total_errors / self.total_requests

    @property
    def is_throttled(self) -> bool:
        """``True`` while the provider is known to be rejecting requests."""
        return time.monotonic() < self.throttled_until

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable representation."""
        return {
            "url": self.url,
            "weight": self.weight,
            "total_requests": self.total_requests,
            "total_errors": self.total_errors,
            "error_rate": round(self.error_rate, 4),
            "avg_latency_ms": round(self.avg_latency_ms, 1),
            "enabled": self.enabled,
            "throttled": self.is_throttled,
            "throttle_reason": self.throttle_reason,
        }


class CircuitBreaker:
    """Trips after repeated failures and re-enables after a cool-down.

    An endpoint that rejects a specific method (for example a node that
    blocks ``eth_call``) fails on every request, so the breaker trips after
    a small number of consecutive failures and the pool stops using it.

    Example:
        >>> breaker = CircuitBreaker(failure_threshold=3, reset_timeout=30)
        >>> breaker.record_success()
        >>> breaker.allow()
        True
    """

    def __init__(self, failure_threshold: int = 3, reset_timeout: float = 60.0) -> None:
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self._failures = 0
        self._opened_at = 0.0
        self._lock = threading.Lock()

    def allow(self) -> bool:
        """Return ``True`` when requests may be issued."""
        with self._lock:
            if self._failures < self.failure_threshold:
                return True
            if time.monotonic() - self._opened_at >= self.reset_timeout:
                # Half-open: allow one probe through.
                self._failures = self.failure_threshold - 1
                return True
            return False

    def record_success(self) -> None:
        """Reset the breaker after a successful call."""
        with self._lock:
            self._failures = 0

    def record_failure(self) -> None:
        """Count a failure and trip the breaker when the threshold is hit."""
        with self._lock:
            self._failures += 1
            if self._failures >= self.failure_threshold:
                self._opened_at = time.monotonic()

    @property
    def failures(self) -> int:
        """Current consecutive failure count."""
        with self._lock:
            return self._failures


class AdaptiveRateController:
    """Adjusts request rate and concurrency from observed latency and errors.

    The controller reacts to two signals:

    * a rising error ratio triggers an immediate downscale,
    * improving latency with a clean error ratio triggers a gradual upscale.

    The rate is a ceiling on requests per second, not a floor: a burst is
    still allowed through the token bucket's capacity.

    Example:
        >>> ctl = AdaptiveRateController(min_rate=1.0, max_rate=100.0)
        >>> ctl.observe(latency_ms=120.0, ok=True)
        >>> ctl.rate
        10.0
    """

    def __init__(
        self,
        min_rate: float = 1.0,
        max_rate: float = 200.0,
        start_rate: float = 10.0,
        window: int = 40,
        target_error_rate: float = 0.15,
    ) -> None:
        self.min_rate = float(min_rate)
        self.max_rate = float(max_rate)
        self.rate = float(start_rate)
        self.window = window
        self.target_error_rate = target_error_rate
        self._samples: list[bool] = []
        self._latencies: list[float] = []
        self._lock = threading.Lock()

    def observe(self, latency_ms: float, ok: bool) -> None:
        """Record one request outcome and adjust the rate."""
        with self._lock:
            self._samples.append(ok)
            self._latencies.append(latency_ms)
            if len(self._samples) > self.window:
                self._samples.pop(0)
                self._latencies.pop(0)
            if len(self._samples) < max(8, self.window // 4):
                return

            error_rate = 1.0 - (sum(self._samples) / len(self._samples))
            if error_rate > self.target_error_rate:
                self.rate = max(self.min_rate, self.rate * 0.6)
            elif error_rate < self.target_error_rate * 0.4:
                self.rate = min(self.max_rate, self.rate * 1.15)
            elif error_rate < self.target_error_rate:
                self.rate = min(self.max_rate, self.rate * 1.03)

    def stats(self) -> dict[str, Any]:
        """Return a JSON-serialisable snapshot."""
        with self._lock:
            samples = list(self._samples)
            latencies = list(self._latencies)
        error_rate = 1.0 - (sum(samples) / len(samples)) if samples else 0.0
        avg_latency = sum(latencies) / len(latencies) if latencies else 0.0
        return {
            "rate": round(self.rate, 2),
            "samples": len(samples),
            "error_rate": round(error_rate, 4),
            "avg_latency_ms": round(avg_latency, 1),
        }


class EndpointPool:
    """A weighted pool of endpoints for one chain, with health tracking.

    Each endpoint carries its own token bucket, so the pool's request rate is
    the sum of the per-endpoint allowances. That matters because public
    providers enforce their quota per host: one fast host must not be able to
    consume the whole budget and get the others throttled.

    Example:
        >>> pool = EndpointPool("btc", [{"url": "https://example.org/api", "weight": 2}])
        >>> pool.pick().url
        'https://example.org/api'
    """

    def __init__(
        self,
        name: str,
        endpoints: Sequence[dict[str, Any]],
        base_rps: float = 5.0,
        max_workers: int = 8,
        timeout: float = 20.0,
    ) -> None:
        self.name = name
        self.timeout = timeout
        self.base_rps = base_rps
        self.max_workers = max_workers
        self._endpoints: list[dict[str, Any]] = []
        self._stats: dict[str, EndpointStats] = {}
        self._breakers: dict[str, CircuitBreaker] = {}
        self._buckets: dict[str, TokenBucket] = {}
        self._controllers: dict[str, AdaptiveRateController] = {}
        self._controller = AdaptiveRateController(
            min_rate=max(0.5, base_rps * 0.25),
            max_rate=max(1.0, base_rps * 6),
        )
        self._lock = threading.Lock()
        self._rr = 0
        self._sticky_url: str | None = None

        for entry in endpoints:
            url = entry.get("url", "").strip()
            if not url:
                continue
            weight = int(entry.get("weight", 1))
            # A per-endpoint rate may override the pool default, which is how
            # hosts with stricter quotas are configured.
            endpoint_rps = float(entry.get("rps", base_rps))
            self._endpoints.append({"url": url, "weight": max(1, weight), **entry})
            self._stats[url] = EndpointStats(url=url, weight=weight)
            self._breakers[url] = CircuitBreaker()
            self._buckets[url] = TokenBucket(rate=max(0.5, endpoint_rps))
            self._controllers[url] = AdaptiveRateController(
                min_rate=max(0.25, endpoint_rps * 0.2),
                max_rate=max(1.0, endpoint_rps * 4),
                start_rate=endpoint_rps,
            )

    @property
    def endpoints(self) -> list[dict[str, Any]]:
        """Configured endpoint definitions."""
        return list(self._endpoints)

    @property
    def controller(self) -> AdaptiveRateController:
        """The adaptive rate controller driving this pool."""
        return self._controller

    def pick(self, exclude: str | None = None, sticky: bool = False) -> dict[str, Any] | None:
        """Choose the next healthy endpoint honouring configured weights.

        Args:
            exclude: URL to skip, used to move away from an endpoint that just
                rate-limited the caller.
            sticky: When ``True``, keep using the same endpoint as long as it
                stays healthy. Batched providers serialise the calls inside
                one request, so a client that stays on one host gets the
                connection reuse that a client that hops between hosts does
                not.
        """
        with self._lock:
            if not self._endpoints:
                return None
            healthy = [
                ep
                for ep in self._endpoints
                if ep["url"] != exclude
                and self._breakers[ep["url"]].allow()
                and self._stats[ep["url"]].enabled
                and not self._stats[ep["url"]].is_throttled
            ]
            if not healthy:
                # Every endpoint is excluded, tripped or throttled: fall back
                # to the endpoints that are merely excluded, then to all of
                # them, so the request still has a chance.
                healthy = [
                    ep for ep in self._endpoints if ep["url"] != exclude
                ] or list(self._endpoints)

            if sticky and self._sticky_url:
                for ep in healthy:
                    if ep["url"] == self._sticky_url:
                        return ep

            total = sum(ep["weight"] for ep in healthy)
            target = (self._rr % total) + 1
            self._rr += 1
            acc = 0
            chosen = healthy[-1]
            for ep in healthy:
                acc += ep["weight"]
                if target <= acc:
                    chosen = ep
                    break
            self._sticky_url = chosen["url"]
            return chosen

    def pick_round_robin(self, exclude: str | None = None) -> dict[str, Any] | None:
        """Choose the next endpoint, cycling through the healthy ones.

        Round-robin spreads the load over independent providers so no single
        host's quota is exhausted while the others sit idle. The weighted
        picker would send every third request to the same host, which is
        exactly what exhausts a per-host quota.
        """
        with self._lock:
            if not self._endpoints:
                return None
            healthy = [
                ep
                for ep in self._endpoints
                if ep["url"] != exclude
                and self._breakers[ep["url"]].allow()
                and self._stats[ep["url"]].enabled
                and not self._stats[ep["url"]].is_throttled
            ]
            if not healthy:
                healthy = [
                    ep for ep in self._endpoints if ep["url"] != exclude
                ] or list(self._endpoints)
            index = self._rr % len(healthy)
            self._rr += 1
            return healthy[index]

    def mark_throttled(self, url: str, seconds: float, reason: str = "") -> None:
        """Record that a provider throttled the caller.

        The endpoint is skipped until the cool-down expires, which keeps the
        other endpoints in the pool carrying the load instead of hammering a
        host that is already refusing requests.
        """
        st = self._stats.get(url)
        if st is None:
            return
        st.throttled_until = time.monotonic() + max(1.0, seconds)
        st.throttle_reason = reason[:200]

    def bucket(self, url: str) -> TokenBucket:
        """Return the rate-limit bucket for an endpoint."""
        return self._buckets[url]

    def breaker(self, url: str) -> CircuitBreaker:
        """Return the circuit breaker for an endpoint."""
        return self._breakers[url]

    def endpoint_controller(self, url: str) -> AdaptiveRateController:
        """Return the adaptive controller that governs a single endpoint."""
        return self._controllers.get(url, self._controller)

    def stats(self, url: str) -> EndpointStats:
        """Return the health statistics for an endpoint."""
        return self._stats[url]

    def observe(self, url: str, latency_ms: float, ok: bool, status: int | None = None) -> None:
        """Record the outcome of a request against an endpoint.

        A rate-limited endpoint (HTTP 429) is penalised immediately: the
        circuit breaker counts it as a failure and that endpoint's adaptive
        controller sees it as an error, which makes the pool favour the
        other endpoints and slows the offending one down.
        """
        st = self._stats[url]
        st.total_requests += 1
        st.total_latency_ms += latency_ms
        if ok:
            st.consecutive_errors = 0
            self._breakers[url].record_success()
        else:
            st.total_errors += 1
            st.consecutive_errors += 1
            self._breakers[url].record_failure()
        self.endpoint_controller(url).observe(latency_ms, ok)
        self._controller.observe(latency_ms, ok)

    def snapshot(self) -> list[dict[str, Any]]:
        """Return per-endpoint health snapshots."""
        return [self._stats[ep["url"]].as_dict() for ep in self._endpoints]

    def apply_controller(self) -> None:
        """Push each endpoint's adaptive rate into its own token bucket."""
        for url, controller in self._controllers.items():
            bucket = self._buckets.get(url)
            if bucket is not None:
                bucket.set_rate(controller.rate)
    def apply_controller(self) -> None:
        """Push the adaptive controller's rate into every endpoint bucket."""
        rate = self._controller.rate
        for bucket in self._buckets.values():
            bucket.set_rate(rate)
