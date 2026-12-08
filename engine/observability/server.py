"""Observability dashboard server.

Serves a single-page dashboard plus a small JSON API, reading everything
from the engine's SQLite ledger. The server is dependency-free: it uses
:mod:`http.server` from the standard library, so no extra packages are
needed to run it.

Endpoints:

``GET /``                — the dashboard page
``GET /api/summary``     — headline counters, rates and health
``GET /api/series``      — time series for the charts
``GET /api/hits``        — the funded-wallet table
``GET /api/endpoints``   — per-endpoint health table

Example:
    >>> from engine.observability.server import DashboardServer
    >>> server = DashboardServer(db_path="data/wallet_engine.db", port=8765)
    >>> server.url
    'http://127.0.0.1:8765'
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..funded_ledger.ledger import Ledger

#: Directory containing the dashboard's static assets.
STATIC_DIR = Path(__file__).resolve().parent / "static"


class DashboardHandler(BaseHTTPRequestHandler):
    """Request handler for the dashboard server."""

    server_version = "wallet-engine-dashboard/1.0"

    @property
    def ledger(self) -> Ledger:
        """The ledger this handler reads from."""
        return self.server.ledger  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        """Silence the default stderr access log."""
        return

    def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        """Route GET requests."""
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)

        try:
            if route == "/":
                self._serve_page()
            elif route == "/api/summary":
                self._serve_json(self._summary())
            elif route == "/api/series":
                limit = int(query.get("limit", ["500"])[0])
                self._serve_json(self._series(limit))
            elif route == "/api/hits":
                limit = int(query.get("limit", ["200"])[0])
                self._serve_json(self._hits(limit))
            elif route == "/api/endpoints":
                self._serve_json(self._endpoints())
            elif route == "/api/health":
                self._serve_json(self._health())
            else:
                self._serve_json({"error": "not found"}, status=404)
        except Exception as exc:
            self._serve_json({"error": str(exc)}, status=500)

    # -- payload builders -------------------------------------------------

    def _current_run_id(self) -> str | None:
        """Return the identifier of the run whose samples should be shown."""
        latest = self.ledger.latest_run() or {}
        run_id = latest.get("run_id")
        return str(run_id) if run_id else None

    def _summary(self) -> dict[str, Any]:
        ledger = self.ledger
        stats = ledger.stats().as_dict()
        latest_run = ledger.latest_run() or {}
        run_id = self._current_run_id()
        samples = ledger.metric_samples(limit=2, run_id=run_id)
        current = samples[-1] if samples else {}

        # Uptime comes from the run's start time. A finished run reports its
        # full duration; a live run keeps counting from the start.
        uptime = 0.0
        started_at = latest_run.get("started_at")
        if started_at:
            ended_at = latest_run.get("ended_at") or time.time()
            uptime = max(0.0, float(ended_at) - float(started_at))

        return {
            "generated_at": time.time(),
            "stats": stats,
            "latest_run": latest_run,
            "uptime_seconds": uptime,
            "current": {
                "phrases": current.get("phrases", 0),
                "addresses": current.get("addresses", 0),
                "probes": current.get("probes", 0),
                "hits": current.get("hits", 0),
                "errors": current.get("errors", 0),
                "throughput": current.get("throughput", 0.0),
                "latency_ms": current.get("latency_ms", 0.0),
                "rates": json.loads(current.get("rates_json") or "{}"),
            },
            "hits_by_chain": ledger.hits_by_chain(),
            "hits_by_asset": ledger.hits_by_asset(),
        }

    def _series(self, limit: int) -> dict[str, Any]:
        ledger = self.ledger
        run_id = self._current_run_id()
        samples = ledger.metric_samples(limit=limit, run_id=run_id)
        chain_rows = ledger.chain_samples(limit=limit * 4, run_id=run_id)
        return {
            "run_id": run_id,
            "samples": [
                {
                    "t": row["sampled_at"],
                    "phrases": row["phrases"],
                    "addresses": row["addresses"],
                    "probes": row["probes"],
                    "hits": row["hits"],
                    "errors": row["errors"],
                    "throughput": row["throughput"],
                    "latency_ms": row["latency_ms"],
                }
                for row in samples
            ],
            "chains": [
                {
                    "t": row["sampled_at"],
                    "chain": row["chain"],
                    "probes": row["probes"],
                    "errors": row["errors"],
                    "rate": row["rate"],
                    "latency_ms": row["latency_ms"],
                    "error_rate": row["error_rate"],
                }
                for row in chain_rows
            ],
        }

    def _hits(self, limit: int) -> list[dict[str, Any]]:
        return self.ledger.hits(limit=limit)

    def _endpoints(self) -> dict[str, Any]:
        run_id = self._current_run_id()
        samples = self.ledger.metric_samples(limit=1, run_id=run_id)
        if not samples:
            samples = self.ledger.metric_samples(limit=1)
        if not samples:
            return {}
        return json.loads(samples[-1].get("health_json") or "{}")

    def _health(self) -> dict[str, Any]:
        """Summarise endpoint health into a single verdict."""
        endpoints = self._endpoints()
        total = 0
        errors = 0
        unhealthy: list[str] = []
        for chain, items in endpoints.items():
            for endpoint in items:
                total += int(endpoint.get("total_requests", 0))
                errors += int(endpoint.get("total_errors", 0))
                if not endpoint.get("enabled", True):
                    unhealthy.append(f"{chain}:{endpoint.get('url')}")
        error_rate = (errors / total) if total else 0.0
        if not endpoints:
            verdict = "idle"
        elif unhealthy or error_rate > 0.5:
            verdict = "degraded"
        elif error_rate > 0.15:
            verdict = "warn"
        else:
            verdict = "healthy"
        return {
            "verdict": verdict,
            "total_requests": total,
            "total_errors": errors,
            "error_rate": error_rate,
            "unhealthy": unhealthy,
        }

    # -- response helpers -------------------------------------------------

    def _serve_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_page(self) -> None:
        index = STATIC_DIR / "index.html"
        if not index.exists():
            self._serve_json({"error": "dashboard assets missing"}, status=500)
            return
        body = index.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


@dataclass
class DashboardServer:
    """Serves the observability dashboard over HTTP.

    Args:
        db_path: Path to the engine's SQLite ledger.
        host: Interface to bind.
        port: TCP port to bind. Use ``0`` to let the OS pick one.
    """

    db_path: str = "data/wallet_engine.db"
    host: str = "127.0.0.1"
    port: int = 8765

    def __post_init__(self) -> None:
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._ledger: Ledger | None = None

    @property
    def ledger(self) -> Ledger:
        """The ledger connection used by the handler."""
        if self._ledger is None:
            self._ledger = Ledger(self.db_path)
        return self._ledger

    @property
    def url(self) -> str:
        """The URL the dashboard is reachable at."""
        if self._httpd is not None:
            return f"http://{self.host}:{self._httpd.server_address[1]}"
        return f"http://{self.host}:{self.port}"

    def start(self) -> str:
        """Start serving in a background thread.

        Returns:
            The URL the dashboard is reachable at.
        """
        if self._httpd is not None:
            return self.url

        httpd = ThreadingHTTPServer((self.host, self.port), DashboardHandler)
        httpd.ledger = self.ledger  # type: ignore[attr-defined]
        httpd.daemon_threads = True
        self._httpd = httpd

        thread = threading.Thread(target=httpd.serve_forever, name="dashboard", daemon=True)
        thread.start()
        self._thread = thread
        return self.url

    def stop(self) -> None:
        """Stop serving and release the ledger."""
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        if self._ledger is not None:
            self._ledger.close()
            self._ledger = None

    def serve_forever(self) -> None:
        """Serve in the foreground until interrupted."""
        self.start()
        try:
            while self._thread is not None and self._thread.is_alive():
                self._thread.join(timeout=1.0)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()
