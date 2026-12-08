"""Console reporting and CSV export for funded-wallet hits.

The reporter keeps the console output compact: it prints a live status line
and a formatted table for every hit, then mirrors each hit into a CSV file so
the results are available even when the console is detached.

Example:
    >>> reporter = Reporter(export_dir="data/exports")
    >>> reporter.report_hit({"chain": "btc", "address": "1abc", "asset": "BTC"})
"""

from __future__ import annotations

import csv
import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

#: Column order used for the per-hit CSV export.
HIT_COLUMNS = [
    "found_at",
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
]


def _configure_console_encoding() -> None:
    """Make the console able to render Chinese text on Windows.

    Windows consoles frequently default to a legacy code page (GBK on zh-CN
    systems), which mangles UTF-8 output. The stream is reconfigured to UTF-8
    with ``errors="replace"`` so status lines stay readable.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


@dataclass
class Reporter:
    """Prints hits to the console and mirrors them into a CSV file.

    Args:
        export_dir: Directory receiving ``funded_hits.csv``.
        stream: Output stream, defaults to standard output.
        quiet: Suppress per-hit console output.
    """

    export_dir: str | os.PathLike[str] = "data/exports"
    stream: TextIO = field(default_factory=lambda: sys.stdout)
    quiet: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _count: int = field(default=0, repr=False)

    def __post_init__(self) -> None:
        _configure_console_encoding()
        self.directory = Path(self.export_dir)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.csv_path = self.directory / "funded_hits.csv"
        if not self.csv_path.exists():
            with self.csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
                csv.DictWriter(handle, fieldnames=HIT_COLUMNS).writeheader()

    def report_hit(self, record: dict[str, Any]) -> None:
        """Print and persist one funded-wallet hit."""
        payload = dict(record)
        payload.setdefault("found_at", time.strftime("%Y-%m-%dT%H:%M:%S"))
        payload.setdefault("decimals", 0)
        payload.setdefault("normalized", 0.0)
        payload.setdefault("path", "")
        payload.setdefault("script_type", "")
        payload.setdefault("phrase", "")
        payload.setdefault("word_count", 0)

        with self._lock:
            self._count += 1
            with self.csv_path.open("a", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(handle, fieldnames=HIT_COLUMNS)
                writer.writerow({key: payload.get(key, "") for key in HIT_COLUMNS})
            if not self.quiet:
                self.stream.write(self._format_hit(payload, self._count))
                self.stream.flush()

    def report_status(self, payload: dict[str, Any]) -> None:
        """Print a one-line status update."""
        if self.quiet:
            return
        with self._lock:
            self.stream.write(self._format_status(payload))
            self.stream.flush()

    def report_error(self, message: str) -> None:
        """Print an error message to stderr."""
        with self._lock:
            sys.stderr.write(f"[error] {message}\n")
            sys.stderr.flush()

    @property
    def count(self) -> int:
        """Number of hits reported so far."""
        return self._count

    @staticmethod
    def _format_hit(record: dict[str, Any], index: int) -> str:
        chain = str(record.get("chain", "?")).upper()
        asset = record.get("asset", "?")
        amount = record.get("amount", 0)
        decimals = int(record.get("decimals", 0) or 0)
        normalized = record.get("normalized", 0.0)
        address = record.get("address", "")
        path = record.get("path", "")
        stamp = record.get("found_at", "")
        return (
            f"\n{'=' * 78}\n"
            f"[#{index}] FUNDED WALLET FOUND  {stamp}\n"
            f"  chain   : {chain}\n"
            f"  asset   : {asset}\n"
            f"  amount  : {amount} raw units = {normalized} {asset}\n"
            f"  address : {address}\n"
            f"  path    : {path}\n"
            f"{'=' * 78}\n"
        )

    @staticmethod
    def _format_status(payload: dict[str, Any]) -> str:
        parts = [
            f"phrases={payload.get('phrases', 0)}",
            f"addresses={payload.get('addresses', 0)}",
            f"probes={payload.get('probes', 0)}",
            f"hits={payload.get('hits', 0)}",
            f"throughput={payload.get('rate', 0):.2f}/s",
            f"elapsed={payload.get('elapsed', 0):.0f}s",
        ]
        return "\r[status] " + "  ".join(parts) + "   "
