"""SQLite ledger for funded-wallet hits and run bookkeeping.

Only addresses with a non-zero balance reach this layer. The ledger stores:

* ``phrases`` — every generated phrase with its entropy metrics,
* ``addresses`` — every derived address that was probed,
* ``funded_wallets`` — the hits, one row per (phrase, address, asset),
* ``runs`` — per-run statistics for the dashboard and resume logic.

Example:
    >>> ledger = Ledger(":memory:")
    >>> ledger.record_run(run_id="r1", started_at=0.0)
    >>> ledger.close()
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

SCHEMA = """
CREATE TABLE IF NOT EXISTS phrases (
    phrase_id       TEXT PRIMARY KEY,
    phrase          TEXT NOT NULL,
    word_count      INTEGER NOT NULL,
    entropy_sha256  TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'csprng',
    metrics_json    TEXT NOT NULL DEFAULT '{}',
    created_at      REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS addresses (
    address      TEXT NOT NULL,
    chain        TEXT NOT NULL,
    script_type  TEXT NOT NULL,
    path         TEXT NOT NULL,
    phrase_id    TEXT NOT NULL,
    probed_at    REAL,
    PRIMARY KEY (address, chain)
);

CREATE TABLE IF NOT EXISTS funded_wallets (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    phrase_id   TEXT NOT NULL,
    address     TEXT NOT NULL,
    chain       TEXT NOT NULL,
    asset       TEXT NOT NULL,
    amount      TEXT NOT NULL,
    decimals    INTEGER NOT NULL,
    normalized  REAL NOT NULL,
    path        TEXT,
    script_type TEXT,
    source      TEXT,
    found_at    REAL NOT NULL,
    UNIQUE (address, chain, asset)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id       TEXT PRIMARY KEY,
    started_at   REAL NOT NULL,
    ended_at     REAL,
    status       TEXT NOT NULL DEFAULT 'running',
    phrases      INTEGER NOT NULL DEFAULT 0,
    addresses    INTEGER NOT NULL DEFAULT 0,
    probes       INTEGER NOT NULL DEFAULT 0,
    hits         INTEGER NOT NULL DEFAULT 0,
    notes        TEXT
);

CREATE TABLE IF NOT EXISTS metric_samples (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL,
    sampled_at  REAL NOT NULL,
    phrases     INTEGER NOT NULL DEFAULT 0,
    addresses   INTEGER NOT NULL DEFAULT 0,
    probes      INTEGER NOT NULL DEFAULT 0,
    hits        INTEGER NOT NULL DEFAULT 0,
    errors      INTEGER NOT NULL DEFAULT 0,
    throughput  REAL NOT NULL DEFAULT 0,
    latency_ms  REAL NOT NULL DEFAULT 0,
    rates_json  TEXT NOT NULL DEFAULT '{}',
    health_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS chain_samples (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL,
    sampled_at  REAL NOT NULL,
    chain       TEXT NOT NULL,
    probes      INTEGER NOT NULL DEFAULT 0,
    hits        INTEGER NOT NULL DEFAULT 0,
    errors      INTEGER NOT NULL DEFAULT 0,
    rate        REAL NOT NULL DEFAULT 0,
    latency_ms  REAL NOT NULL DEFAULT 0,
    error_rate  REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_addresses_phrase ON addresses(phrase_id);
CREATE INDEX IF NOT EXISTS idx_funded_found ON funded_wallets(found_at);
CREATE INDEX IF NOT EXISTS idx_funded_chain ON funded_wallets(chain);
CREATE INDEX IF NOT EXISTS idx_metrics_run ON metric_samples(run_id, sampled_at);
CREATE INDEX IF NOT EXISTS idx_chain_samples_run ON chain_samples(run_id, sampled_at);
"""


@dataclass
class LedgerStats:
    """Aggregate counts held by the ledger."""

    phrases: int = 0
    addresses: int = 0
    funded_wallets: int = 0
    runs: int = 0

    def as_dict(self) -> dict[str, int]:
        """Return a JSON-serialisable representation."""
        return {
            "phrases": self.phrases,
            "addresses": self.addresses,
            "funded_wallets": self.funded_wallets,
            "runs": self.runs,
        }


class Ledger:
    """Thread-safe SQLite storage for the engine.

    Args:
        path: Database file path, or ``":memory:"`` for an in-memory database.
    """

    def __init__(self, path: str | os.PathLike[str] = "wallet_engine.db") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.commit()

    def close(self) -> None:
        """Close the underlying database connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Ledger":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- phrases ----------------------------------------------------------

    def record_phrase(
        self,
        phrase_id: str,
        phrase: str,
        word_count: int,
        entropy_sha256: str,
        metrics: dict[str, Any],
        source: str = "csprng",
    ) -> None:
        """Insert or ignore a generated phrase."""
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO phrases "
                "(phrase_id, phrase, word_count, entropy_sha256, source, metrics_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (phrase_id, phrase, word_count, entropy_sha256, source, json.dumps(metrics), time.time()),
            )
            self._conn.commit()

    # -- addresses --------------------------------------------------------

    def record_addresses(self, rows: Iterable[Sequence[Any]]) -> int:
        """Bulk-insert derived addresses.

        Args:
            rows: ``(address, chain, script_type, path, phrase_id)`` tuples.

        Returns:
            The number of rows inserted.
        """
        payload = list(rows)
        if not payload:
            return 0
        with self._lock:
            self._conn.executemany(
                "INSERT OR IGNORE INTO addresses (address, chain, script_type, path, phrase_id) "
                "VALUES (?, ?, ?, ?, ?)",
                payload,
            )
            self._conn.commit()
        return len(payload)

    def mark_addresses_probed(self, rows: Iterable[Sequence[Any]]) -> int:
        """Update the ``probed_at`` timestamp for the given addresses.

        Args:
            rows: ``(probed_at, address, chain)`` tuples.
        """
        payload = list(rows)
        if not payload:
            return 0
        with self._lock:
            self._conn.executemany(
                "UPDATE addresses SET probed_at = ? WHERE address = ? AND chain = ?",
                payload,
            )
            self._conn.commit()
        return len(payload)

    # -- hits -------------------------------------------------------------

    def record_hit(
        self,
        phrase_id: str,
        address: str,
        chain: str,
        asset: str,
        amount: int,
        decimals: int,
        normalized: float,
        path: str | None = None,
        script_type: str | None = None,
        source: str | None = None,
    ) -> bool:
        """Record a funded wallet.

        Returns:
            ``True`` when the row was newly inserted, ``False`` when the hit
            had already been recorded.
        """
        with self._lock:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO funded_wallets "
                "(phrase_id, address, chain, asset, amount, decimals, normalized, path, script_type, source, found_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    phrase_id,
                    address,
                    chain,
                    asset,
                    str(amount),
                    decimals,
                    normalized,
                    path,
                    script_type,
                    source,
                    time.time(),
                ),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    # -- metric samples ---------------------------------------------------

    def record_metrics(
        self,
        run_id: str,
        phrases: int,
        addresses: int,
        probes: int,
        hits: int,
        errors: int,
        throughput: float,
        latency_ms: float,
        rates: dict[str, Any],
        health: dict[str, Any],
        chain_rows: Sequence[dict[str, Any]] = (),
    ) -> None:
        """Persist one metric sample for the observability dashboard.

        Args:
            run_id: Identifier of the run the sample belongs to.
            phrases: Cumulative phrase count.
            addresses: Cumulative derived address count.
            probes: Cumulative probe count.
            hits: Cumulative funded-wallet count.
            errors: Cumulative error count.
            throughput: Measured probes per second.
            latency_ms: Average request latency.
            rates: Per-chain adaptive rate snapshot.
            health: Per-chain endpoint health snapshot.
            chain_rows: Per-chain counters for this sample.
        """
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO metric_samples "
                "(run_id, sampled_at, phrases, addresses, probes, hits, errors, "
                " throughput, latency_ms, rates_json, health_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    now,
                    phrases,
                    addresses,
                    probes,
                    hits,
                    errors,
                    throughput,
                    latency_ms,
                    json.dumps(rates),
                    json.dumps(health),
                ),
            )
            if chain_rows:
                self._conn.executemany(
                    "INSERT INTO chain_samples "
                    "(run_id, sampled_at, chain, probes, hits, errors, rate, latency_ms, error_rate) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            run_id,
                            now,
                            row.get("chain", "?"),
                            int(row.get("probes", 0)),
                            int(row.get("hits", 0)),
                            int(row.get("errors", 0)),
                            float(row.get("rate", 0.0)),
                            float(row.get("latency_ms", 0.0)),
                            float(row.get("error_rate", 0.0)),
                        )
                        for row in chain_rows
                    ],
                )
            self._conn.commit()

    def metric_samples(self, limit: int = 500, run_id: str | None = None) -> list[dict[str, Any]]:
        """Return metric samples, oldest first, for charting.

        Args:
            limit: Maximum number of samples returned.
            run_id: When given, only this run's samples are returned.
        """
        sql = "SELECT * FROM metric_samples"
        params: list[Any] = []
        if run_id:
            sql += " WHERE run_id = ?"
            params.append(run_id)
        sql += " ORDER BY sampled_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in reversed(rows)]

    def chain_samples(self, limit: int = 500, run_id: str | None = None) -> list[dict[str, Any]]:
        """Return per-chain samples, oldest first, for charting.

        Args:
            limit: Maximum number of samples returned.
            run_id: When given, only this run's samples are returned.
        """
        sql = "SELECT * FROM chain_samples"
        params: list[Any] = []
        if run_id:
            sql += " WHERE run_id = ?"
            params.append(run_id)
        sql += " ORDER BY sampled_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in reversed(rows)]

    def hits(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Return the recorded hits, newest first."""
        sql = (
            "SELECT f.*, p.phrase, p.word_count, p.source AS phrase_source "
            "FROM funded_wallets f LEFT JOIN phrases p ON p.phrase_id = f.phrase_id "
            "ORDER BY f.found_at DESC"
        )
        if limit:            sql += f" LIMIT {int(limit)}"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [dict(row) for row in rows]

    # -- runs -------------------------------------------------------------

    def record_run(
        self,
        run_id: str,
        started_at: float | None = None,
        status: str = "running",
        notes: str | None = None,
    ) -> None:
        """Create or update a run record."""
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO runs (run_id, started_at, ended_at, status, notes) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, started_at if started_at is not None else time.time(), None, status, notes),
            )
            self._conn.commit()

    def finish_run(
        self,
        run_id: str,
        phrases: int = 0,
        addresses: int = 0,
        probes: int = 0,
        hits: int = 0,
        status: str = "completed",
    ) -> None:
        """Close a run with its final counters."""
        with self._lock:
            self._conn.execute(
                "UPDATE runs SET ended_at = ?, status = ?, phrases = ?, addresses = ?, probes = ?, hits = ? "
                "WHERE run_id = ?",
                (time.time(), status, phrases, addresses, probes, hits, run_id),
            )
            self._conn.commit()

    def latest_run(self) -> dict[str, Any] | None:
        """Return the most recent run record."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def stats(self) -> LedgerStats:
        """Return aggregate counts."""
        with self._lock:
            phrases = self._conn.execute("SELECT COUNT(*) FROM phrases").fetchone()[0]
            addresses = self._conn.execute("SELECT COUNT(*) FROM addresses").fetchone()[0]
            funded = self._conn.execute("SELECT COUNT(*) FROM funded_wallets").fetchone()[0]
            runs = self._conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        return LedgerStats(phrases=phrases, addresses=addresses, funded_wallets=funded, runs=runs)

    def hits_by_chain(self) -> dict[str, int]:
        """Return the hit count per chain."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT chain, COUNT(*) AS n FROM funded_wallets GROUP BY chain"
            ).fetchall()
        return {row["chain"]: row["n"] for row in rows}

    def hits_by_asset(self) -> dict[str, int]:
        """Return the hit count per asset."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT asset, COUNT(*) AS n FROM funded_wallets GROUP BY asset"
            ).fetchall()
        return {row["asset"]: row["n"] for row in rows}

    # -- export -----------------------------------------------------------

    def export_csv(self, path: str | os.PathLike[str]) -> Path:
        """Export all hits to a CSV file.

        Args:
            path: Destination file path.

        Returns:
            The path that was written.
        """
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        columns = [
            "chain",
            "address",
            "asset",
            "amount",
            "decimals",
            "normalized",
            "path",
            "script_type",
            "phrase",
            "word_count",
            "phrase_source",
            "found_at",
        ]
        with self._lock:
            rows = self._conn.execute(
                "SELECT f.chain, f.address, f.asset, f.amount, f.decimals, f.normalized, "
                "f.path, f.script_type, p.phrase, p.word_count, p.source AS phrase_source, f.found_at "
                "FROM funded_wallets f LEFT JOIN phrases p ON p.phrase_id = f.phrase_id "
                "ORDER BY f.found_at DESC"
            ).fetchall()
        with destination.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            for row in rows:
                record = dict(row)
                record["found_at"] = _iso(record["found_at"])
                writer.writerow(record)
        return destination


def _iso(timestamp: float | None) -> str:
    """Format a unix timestamp as an ISO-8601 string."""
    if timestamp is None:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(timestamp))
