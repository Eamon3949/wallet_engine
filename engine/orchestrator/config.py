"""Engine configuration loading and validation."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..balance_probe.private_endpoints import merge_endpoints, private_summary

#: Default relative location of the configuration directory.
DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

#: Built-in endpoint definitions, used when the config file omits a chain.
#: Each entry may carry its own ``rps`` limit, which overrides the pool
#: default for that host. Public providers enforce their quota per host, so
#: the per-host value matters more than the pool-wide one. Leave ``rps``
#: unset to let the adaptive controller find the host's real ceiling.
#:
#: The Bitcoin and Tron endpoints are kept for reference and for users who
#: bring their own API key, but they are not in the default chain set:
#: blockstream publishes a hard cap of 700 requests per hour per IP and
#: Tronscan is limited to three requests per second, so those two chains
#: cannot be scaled on public endpoints.
BUILTIN_ENDPOINTS: dict[str, list[dict[str, Any]]] = {
    "btc": [
        {"url": "https://blockstream.info/api", "weight": 3},
        {"url": "https://mempool.space/api", "weight": 2},
    ],
    "eth": [
        # Each entry is a different provider with its own quota pool. The
        # two publicnode hostnames share one quota, so only one of them is
        # listed; the rest are genuinely independent servers.
        {"url": "https://ethereum-rpc.publicnode.com", "weight": 3},
        {"url": "https://rpc.hyperliquid.xyz/evm", "weight": 3},
        {"url": "https://mainnet.era.zksync.io", "weight": 3},
        {"url": "https://mainnet.mode.network", "weight": 2},
        {"url": "https://rpc.coredao.org", "weight": 2},
        {"url": "https://andromeda.metis.io/?owner=1088", "weight": 2},
        {"url": "https://mainnet.base.org", "weight": 2},
        # drpc rejects batches larger than three requests, optimism rejects
        # batches larger than one hundred, so neither fits the batch path.
    ],
    "tron": [
        {"url": "https://api.trongrid.io", "weight": 2},
        {
            "url": "https://apilist.tronscanapi.com",
            "weight": 2,
            "path_template": "/api/account?address={address}",
        },
    ],
    "sol": [
        # The public Solana mainnet endpoint is the only one that accepts
        # large getMultipleAccounts batches without a key; the alternatives
        # either cap the batch at ten accounts or need an account.
        {"url": "https://api.mainnet-beta.solana.com", "weight": 3},
    ],
}

#: Default per-chain request rates, in requests per second.
#: These are starting points for the adaptive controller, not hard caps: the
#: controller raises the rate while the provider stays healthy and lowers it
#: as soon as throttling starts.
DEFAULT_RATES: dict[str, float] = {"btc": 12.0, "eth": 12.0, "tron": 4.0, "sol": 10.0}

#: Default number of requests issued in parallel per chain.
DEFAULT_WORKERS: dict[str, int] = {"btc": 12, "eth": 4, "tron": 6, "sol": 4}

#: Chains scanned by default. Bitcoin and Tron are excluded because their
#: public endpoints cap out at 0.19 and 3 addresses per second respectively;
#: Ethereum and Solana reach 150 addresses per second on the same hardware.
DEFAULT_CHAINS: list[str] = ["eth", "sol"]


@dataclass
class EngineConfig:
    """Runtime configuration for the collision engine.

    Attributes:
        word_mix: Weighted list of ``(word_count, weight)`` pairs.
        gap_limit: Addresses derived per path.
        chains: Chains to scan.
        btc_purposes: Bitcoin script purposes to derive.
        endpoints: Endpoint definitions per chain.
        rates: Starting request rate per chain.
        batch_sizes: Batch size per chain.
        database_path: SQLite database location.
        export_dir: Directory for CSV exports.
        passphrase: Optional BIP-39 passphrase.
        scan_interval_seconds: Pause between rounds in resident mode.
        max_phrases_per_round: Phrases generated per round.
        erc20_tokens: ``{symbol: (address, decimals)}`` for Ethereum tokens.
        trc20_tokens: ``{symbol: (address, decimals)}`` for Tron tokens.
        spl_mints: ``{symbol: mint_address}`` for Solana tokens.
        selfcheck_interval: Seconds between self-inspection passes.
    """

    word_mix: list[tuple[int, float]] = field(default_factory=lambda: [(12, 50), (18, 30), (24, 20)])
    gap_limit: int = 100
    chains: list[str] = field(default_factory=lambda: list(DEFAULT_CHAINS))
    btc_purposes: list[int] = field(default_factory=lambda: [44, 49, 84, 86])
    endpoints: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: {k: list(v) for k, v in BUILTIN_ENDPOINTS.items()})
    rates: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_RATES))
    workers: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_WORKERS))
    batch_sizes: dict[str, int] = field(default_factory=lambda: {"btc": 1, "eth": 400, "tron": 1, "sol": 100})
    database_path: str = "data/wallet_engine.db"
    export_dir: str = "data/exports"
    passphrase: str = ""
    scan_interval_seconds: float = 0.0
    max_phrases_per_round: int = 5
    adaptive: bool = True
    erc20_tokens: dict[str, tuple[str, int]] = field(default_factory=dict)
    trc20_tokens: dict[str, tuple[str, int]] = field(default_factory=dict)
    spl_mints: dict[str, str] = field(default_factory=dict)
    selfcheck_interval: float = 3600.0

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable representation."""
        return {
            "word_mix": [list(pair) for pair in self.word_mix],
            "gap_limit": self.gap_limit,
            "chains": list(self.chains),
            "btc_purposes": list(self.btc_purposes),
            "endpoints": self.endpoints,
            "rates": self.rates,
            "workers": self.workers,
            "batch_sizes": self.batch_sizes,
            "database_path": self.database_path,
            "export_dir": self.export_dir,
            "passphrase": self.passphrase,
            "scan_interval_seconds": self.scan_interval_seconds,
            "max_phrases_per_round": self.max_phrases_per_round,
            "adaptive": self.adaptive,
            "erc20_tokens": {k: list(v) for k, v in self.erc20_tokens.items()},
            "trc20_tokens": {k: list(v) for k, v in self.trc20_tokens.items()},
            "spl_mints": dict(self.spl_mints),
            "selfcheck_interval": self.selfcheck_interval,
        }


def default_config() -> EngineConfig:
    """Return a configuration populated with the built-in defaults.

    Private endpoints configured through the environment are merged in, so
    they take priority over the public pool without any file edits.
    """
    config = EngineConfig()
    config.endpoints = merge_endpoints(config.endpoints)
    return config


def load_config(path: str | os.PathLike[str] | None = None) -> EngineConfig:
    """Load configuration from a JSON file, falling back to defaults.

    Relative paths inside the configuration (``database_path``,
    ``export_dir``) are resolved against the engine's root directory rather
    than the current working directory, so the engine can be started from
    anywhere.

    Args:
        path: Path to ``engine.json``. When omitted, the default config
            directory is searched.

    Returns:
        The loaded configuration.

    Raises:
        FileNotFoundError: If an explicit path does not exist.
        ValueError: If the file contains invalid JSON or an invalid shape.
    """
    if path is None:
        candidate = DEFAULT_CONFIG_DIR / "engine.json"
        if not candidate.exists():
            config = default_config()
            _resolve_paths(config)
            return config
        path = candidate
    else:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"config file not found: {path}")

    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {path}: {exc}") from exc
    config = config_from_dict(raw)
    _resolve_paths(config)
    return config


#: Root of the engine checkout, used to anchor relative output paths.
ENGINE_ROOT = Path(__file__).resolve().parents[2]


def _resolve_paths(config: EngineConfig) -> None:
    """Anchor relative output paths to the engine root.

    Without this, running ``python -m engine.cli run`` from another
    directory would scatter the database and the exports across the user's
    filesystem.
    """
    for attribute in ("database_path", "export_dir"):
        value = getattr(config, attribute)
        if not value:
            continue
        candidate = Path(value)
        if not candidate.is_absolute():
            setattr(config, attribute, str((ENGINE_ROOT / candidate).resolve()))


def config_from_dict(raw: dict[str, Any]) -> EngineConfig:
    """Build an :class:`EngineConfig` from a plain dictionary."""
    config = default_config()
    if "word_mix" in raw:
        config.word_mix = [(int(wc), float(w)) for wc, w in raw["word_mix"]]
    if "gap_limit" in raw:
        config.gap_limit = int(raw["gap_limit"])
    if "chains" in raw:
        config.chains = [str(c).lower() for c in raw["chains"]]
    if "btc_purposes" in raw:
        config.btc_purposes = [int(p) for p in raw["btc_purposes"]]
    if "endpoints" in raw:
        config.endpoints = {k: list(v) for k, v in raw["endpoints"].items()}
    if "rates" in raw:
        config.rates = {k: float(v) for k, v in raw["rates"].items()}
    if "workers" in raw:
        config.workers = {k: int(v) for k, v in raw["workers"].items()}
    if "batch_sizes" in raw:
        config.batch_sizes = {k: int(v) for k, v in raw["batch_sizes"].items()}
    for key in ("database_path", "export_dir", "passphrase"):
        if key in raw:
            setattr(config, key, str(raw[key]))
    if "scan_interval_seconds" in raw:
        config.scan_interval_seconds = float(raw["scan_interval_seconds"])
    if "max_phrases_per_round" in raw:
        config.max_phrases_per_round = int(raw["max_phrases_per_round"])
    if "adaptive" in raw:
        config.adaptive = bool(raw["adaptive"])
    if "erc20_tokens" in raw:
        config.erc20_tokens = {
            k: (str(v[0]), int(v[1])) for k, v in raw["erc20_tokens"].items()
        }
    if "trc20_tokens" in raw:
        config.trc20_tokens = {
            k: (str(v[0]), int(v[1])) for k, v in raw["trc20_tokens"].items()
        }
    if "spl_mints" in raw:
        config.spl_mints = {k: str(v) for k, v in raw["spl_mints"].items()}
    if "selfcheck_interval" in raw:
        config.selfcheck_interval = float(raw["selfcheck_interval"])
    # Private endpoints from the environment take priority over the public
    # pool defined in the file.
    config.endpoints = merge_endpoints(config.endpoints)
    return config


def write_config(config: EngineConfig, path: str | os.PathLike[str]) -> Path:
    """Write a configuration to disk as pretty-printed JSON.

    Paths inside the engine root are stored relative so the file stays
    portable: a configuration written on one machine still works after the
    repository is moved or cloned elsewhere.

    Args:
        config: The configuration to serialise.
        path: Destination file path.

    Returns:
        The path that was written.
    """
    payload = config.as_dict()
    for key in ("database_path", "export_dir"):
        value = payload.get(key)
        if not value:
            continue
        candidate = Path(value)
        if candidate.is_absolute():
            try:
                payload[key] = candidate.relative_to(ENGINE_ROOT).as_posix()
            except ValueError:
                # Outside the engine root: keep the absolute path.
                pass
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return destination
