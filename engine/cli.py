"""Command-line interface for the wallet collision engine.

Commands:

* ``init``    — write the default configuration files,
* ``run``     — start the resident scan loop,
* ``probe``   — probe explicit addresses once,
* ``export``  — export the ledger to CSV,
* ``stats``   — show ledger and endpoint statistics.

Example:
    >>> python -m engine.cli stats --db data/wallet_engine.db
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Sequence

from .alerting.reporter import Reporter
from .balance_probe.probers import BtcProber, EthProber, SolProber, TronProber
from .balance_probe.transport import EndpointPool
from .funded_ledger.ledger import Ledger
from .observability.server import DashboardServer
from .orchestrator.config import DEFAULT_CONFIG_DIR, EngineConfig, load_config, write_config
from .orchestrator.runner import EngineRunner


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for the CLI."""
    parser = argparse.ArgumentParser(
        prog="wallet_engine",
        description="BIP-39 mnemonic collision engine with on-chain balance probing.",
    )
    parser.add_argument("--config", help="path to engine.json")
    parser.add_argument("--db", help="override the SQLite database path")
    sub = parser.add_subparsers(dest="command", required=True)

    init_cmd = sub.add_parser("init", help="write default configuration files")
    init_cmd.add_argument("--force", action="store_true", help="overwrite existing files")

    run_cmd = sub.add_parser("run", help="start the resident scan loop")
    run_cmd.add_argument("--rounds", type=int, default=0, help="number of rounds (0 = run until stopped)")
    run_cmd.add_argument("--gap", type=int, help="override the gap limit")
    run_cmd.add_argument("--phrases", type=int, help="override phrases generated per round")
    run_cmd.add_argument("--chains", help="comma-separated chain list")
    run_cmd.add_argument("--quiet", action="store_true", help="suppress per-hit output")
    run_cmd.add_argument(
        "--selfcheck-interval",
        type=float,
        default=None,
        help="seconds between self-inspection passes (default: from config, 3600)",
    )
    run_cmd.add_argument(
        "--no-selfcheck",
        action="store_true",
        help="disable the periodic self-inspection",
    )
    run_cmd.add_argument(
        "--dashboard-port",
        type=int,
        default=0,
        help="start the observability dashboard on this port (0 = disabled)",
    )
    run_cmd.add_argument(
        "--dashboard-host",
        default="127.0.0.1",
        help="interface the dashboard binds to",
    )

    dash_cmd = sub.add_parser("dashboard", help="serve the observability dashboard")
    dash_cmd.add_argument("--port", type=int, default=8765, help="TCP port to bind")
    dash_cmd.add_argument("--host", default="127.0.0.1", help="interface to bind")

    selfcheck_cmd = sub.add_parser("selfcheck", help="run a self-inspection pass and print the report")
    selfcheck_cmd.add_argument(
        "--interval",
        type=float,
        default=3600.0,
        help="interval used by the runner this report is compared against",
    )
    selfcheck_cmd.add_argument("--history", type=int, default=0, help="print the last N stored reports")

    history_cmd = sub.add_parser("selfcheck-history", help="print stored self-inspection reports from disk")
    history_cmd.add_argument("--limit", type=int, default=0, help="print only the last N reports")

    probe_cmd = sub.add_parser("probe", help="probe explicit addresses")
    probe_cmd.add_argument("addresses", nargs="+", help="addresses to probe")
    probe_cmd.add_argument("--chain", required=True, choices=["btc", "eth", "tron", "sol"])

    export_cmd = sub.add_parser("export", help="export hits to CSV")
    export_cmd.add_argument("--out", help="output CSV path")

    sub.add_parser("stats", help="show ledger statistics")
    return parser


def _resolve_config(args: argparse.Namespace) -> EngineConfig:
    config = load_config(args.config)
    if args.db:
        config.database_path = args.db
    return config


def cmd_init(args: argparse.Namespace) -> int:
    """Write the default configuration files.

    Existing files are left untouched unless ``--force`` is given, so the
    command is safe to run on a fresh clone.
    """
    directory = Path(args.config).parent if args.config else DEFAULT_CONFIG_DIR
    directory.mkdir(parents=True, exist_ok=True)
    config = load_config(args.config) if args.config else load_config(None)
    config_path = directory / "engine.json"
    if config_path.exists() and not args.force:
        print(f"[skip] {config_path} already exists (use --force to overwrite)")
    else:
        write_config(config, config_path)
        print(f"[ok]   wrote {config_path}")

    rpc_path = directory / "rpc.json"
    if rpc_path.exists() and not args.force:
        print(f"[skip] {rpc_path} already exists (use --force to overwrite)")
    else:
        rpc_path.write_text(
            json.dumps(
                {
                    "_comment": (
                        "Reference of the RPC endpoints the engine uses. The live "
                        "configuration lives in engine.json; this file documents each "
                        "provider and its limits."
                    ),
                    "endpoints": config.endpoints,
                    "rates": config.rates,
                    "notes": [
                        "Set WALLET_ENGINE_ETH_RPC, WALLET_ENGINE_BTC_API, "
                        "WALLET_ENGINE_TRON_API or WALLET_ENGINE_SOL_RPC to add a "
                        "private endpoint; it takes priority over this pool.",
                    ],
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        print(f"[ok]   wrote {rpc_path}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """Start the resident scan loop."""
    config = _resolve_config(args)
    if args.gap:
        config.gap_limit = args.gap
    if args.phrases:
        config.max_phrases_per_round = args.phrases
    if args.chains:
        config.chains = [c.strip().lower() for c in args.chains.split(",") if c.strip()]

    reporter = Reporter(export_dir=config.export_dir, quiet=args.quiet)
    interval = args.selfcheck_interval if args.selfcheck_interval is not None else config.selfcheck_interval
    runner = EngineRunner(
        config,
        rounds=args.rounds,
        reporter=reporter,
        selfcheck_interval=interval,
        enable_selfcheck=not args.no_selfcheck,
    )

    dashboard = None
    if args.dashboard_port:
        dashboard = DashboardServer(
            db_path=config.database_path,
            host=args.dashboard_host,
            port=args.dashboard_port,
        )
        url = dashboard.start()
        print(f"[run]  dashboard: {url}")

    print(f"[run]  run_id={runner.summary.run_id} chains={','.join(config.chains)} gap={config.gap_limit}")
    print(f"[run]  database={config.database_path}")
    print(
        f"[run]  self-check every {interval:.0f}s"
        if not args.no_selfcheck
        else "[run]  self-check disabled"
    )
    print("[run]  press Ctrl+C to stop")
    try:
        summary = runner.run()
    finally:
        if dashboard is not None:
            dashboard.stop()
        runner.close()
    print(f"\n[done] {json.dumps(summary.as_dict(), indent=2)}")
    return 0


def cmd_dashboard(args: argparse.Namespace) -> int:
    """Serve the observability dashboard in the foreground."""
    config = _resolve_config(args)
    dashboard = DashboardServer(
        db_path=config.database_path,
        host=args.host,
        port=args.port,
    )
    url = dashboard.start()
    print(f"[dashboard] serving at {url}")
    print(f"[dashboard] reading {config.database_path}")
    print("[dashboard] press Ctrl+C to stop")
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\n[dashboard] stopped")
    finally:
        dashboard.stop()
    return 0


def cmd_selfcheck(args: argparse.Namespace) -> int:
    """Run a self-inspection pass and print the report."""
    config = _resolve_config(args)
    reporter = Reporter(export_dir=config.export_dir, quiet=True)
    runner = EngineRunner(
        config,
        rounds=0,
        reporter=reporter,
        selfcheck_interval=args.interval,
        enable_selfcheck=True,
    )
    try:
        inspector = runner.inspector
        if inspector is None:
            print("[error] self-check is unavailable", file=sys.stderr)
            return 2
        if args.history:
            history = inspector.history(args.history)
            print(json.dumps(history, indent=2, ensure_ascii=False))
            return 0
        report = inspector.inspect()
        print(json.dumps(report.as_dict(), indent=2, ensure_ascii=False))
        return 0
    finally:
        runner.close()


def cmd_selfcheck_history(args: argparse.Namespace) -> int:
    """Print the stored self-inspection history from disk.

    This command reads the JSONL history file directly, so it works even
    when the engine is not running.
    """
    config = _resolve_config(args)
    history_path = Path(config.export_dir).parent / "selfcheck" / "history.jsonl"
    if not history_path.exists():
        print(f"[error] no history file at {history_path}", file=sys.stderr)
        return 2
    lines = history_path.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines if line.strip()]
    if args.limit:
        records = records[-args.limit :]
    print(json.dumps(records, indent=2, ensure_ascii=False))
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    """Probe explicit addresses once and print the funded ones."""
    config = _resolve_config(args)
    endpoints = config.endpoints.get(args.chain) or []
    if not endpoints:
        print(f"[error] no endpoints configured for {args.chain}", file=sys.stderr)
        return 2
    pool = EndpointPool(args.chain, endpoints, base_rps=config.rates.get(args.chain, 5.0))
    prober = {
        "btc": BtcProber,
        "eth": EthProber,
        "tron": TronProber,
        "sol": SolProber,
    }[args.chain](pool)

    hits = prober.probe(args.addresses)
    if not hits:
        print("[probe] no funded addresses found")
        return 0
    for hit in hits:
        print(
            f"[hit]  {hit.chain}  {hit.address}  {hit.amount} raw "
            f"({hit.normalized} {hit.asset})  asset={hit.asset}"
        )
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    """Export the ledger hits to CSV."""
    config = _resolve_config(args)
    destination = args.out or str(Path(config.export_dir) / "funded_wallets.csv")
    with Ledger(config.database_path) as ledger:
        path = ledger.export_csv(destination)
    print(f"[ok]   exported to {path}")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    """Print ledger statistics."""
    config = _resolve_config(args)
    with Ledger(config.database_path) as ledger:
        stats = ledger.stats().as_dict()
        chain_counts = ledger.hits_by_chain()
        asset_counts = ledger.hits_by_asset()
        latest = ledger.latest_run()
    print(json.dumps(
        {
            "database": config.database_path,
            "stats": stats,
            "hits_by_chain": chain_counts,
            "hits_by_asset": asset_counts,
            "latest_run": latest,
        },
        indent=2,
        ensure_ascii=False,
    ))
    return 0


COMMANDS = {
    "init": cmd_init,
    "run": cmd_run,
    "probe": cmd_probe,
    "export": cmd_export,
    "stats": cmd_stats,
    "selfcheck": cmd_selfcheck,
    "selfcheck-history": cmd_selfcheck_history,
    "dashboard": cmd_dashboard,
}


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Argument vector, defaults to ``sys.argv[1:]``.

    Returns:
        The process exit code.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = COMMANDS.get(args.command)
    if handler is None:
        parser.print_help()
        return 2
    try:
        return handler(args)
    except KeyboardInterrupt:
        print("\n[stop] interrupted")
        return 130
    except FileNotFoundError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
