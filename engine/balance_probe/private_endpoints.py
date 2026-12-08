"""Private endpoint support via API keys.

The public providers impose hard per-IP quotas that cap the engine's
throughput:

===========  ==========================================  ===================
chain        public limit                                 effective ceiling
===========  ==========================================  ===================
bitcoin      700 requests per hour per IP                 ~10 addr/s
ethereum     a few large batches per second              ~1500 addr/s
tron         3 requests per second per IP                ~3 addr/s
solana       ~10 accounts per request on some hosts      ~500 addr/s
===========  ==========================================  ===================

Adding a private endpoint with an API key lifts the corresponding limit.
This module reads the keys from the environment and expands them into
endpoint definitions that are merged into the pool.

Recognised environment variables:

``WALLET_ENGINE_ETH_RPC``
    One or more comma-separated Ethereum JSON-RPC URLs. A URL containing
    ``{key}`` is completed with the value of ``WALLET_ENGINE_ETH_KEY``.
``WALLET_ENGINE_BTC_API``
    One or more comma-separated Esplora base URLs. A URL containing
    ``{key}`` is completed with the value of ``WALLET_ENGINE_BTC_KEY``.
``WALLET_ENGINE_TRON_API``
    One or more comma-separated TronGrid base URLs.
``WALLET_ENGINE_SOL_RPC``
    One or more comma-separated Solana JSON-RPC URLs.

Example:
    >>> import os
    >>> os.environ["WALLET_ENGINE_ETH_RPC"] = "https://eth.example/v2/{key}"
    >>> os.environ["WALLET_ENGINE_ETH_KEY"] = "abc123"
    >>> endpoints = private_endpoints()
    >>> endpoints["eth"][0]["url"]
    'https://eth.example/v2/abc123'
"""

from __future__ import annotations

import os
from typing import Any

#: Mapping of chain to the environment variable holding its endpoints.
ENDPOINT_ENV_VARS: dict[str, str] = {
    "btc": "WALLET_ENGINE_BTC_API",
    "eth": "WALLET_ENGINE_ETH_RPC",
    "tron": "WALLET_ENGINE_TRON_API",
    "sol": "WALLET_ENGINE_SOL_RPC",
}

#: Mapping of chain to the environment variable holding its API key.
KEY_ENV_VARS: dict[str, str] = {
    "btc": "WALLET_ENGINE_BTC_KEY",
    "eth": "WALLET_ENGINE_ETH_KEY",
    "tron": "WALLET_ENGINE_TRON_KEY",
    "sol": "WALLET_ENGINE_SOL_KEY",
}

#: Weight applied to a private endpoint. Private endpoints have no shared
#: per-IP quota, so they carry most of the traffic.
PRIVATE_WEIGHT = 10


def private_endpoints() -> dict[str, list[dict[str, Any]]]:
    """Build endpoint definitions from the environment.

    Returns:
        A mapping of chain identifier to endpoint definitions. Chains
        without a configured private endpoint are absent.
    """
    out: dict[str, list[dict[str, Any]]] = {}
    for chain, env_var in ENDPOINT_ENV_VARS.items():
        raw = os.environ.get(env_var, "").strip()
        if not raw:
            continue
        key = os.environ.get(KEY_ENV_VARS.get(chain, ""), "").strip()
        entries: list[dict[str, Any]] = []
        for url in raw.split(","):
            url = url.strip()
            if not url:
                continue
            if "{key}" in url:
                if not key:
                    continue
                url = url.replace("{key}", key)
            entries.append({"url": url, "weight": PRIVATE_WEIGHT, "private": True})
        if entries:
            out[chain] = entries
    return out


def merge_endpoints(
    base: dict[str, list[dict[str, Any]]],
    private: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Merge private endpoints into the public endpoint definitions.

    Private endpoints are placed first so the weighted picker reaches them
    early, while the public endpoints remain as a fallback.

    Args:
        base: Public endpoint definitions per chain.
        private: Private endpoint definitions; discovered from the
            environment when omitted.

    Returns:
        The merged endpoint definitions.
    """
    if private is None:
        private = private_endpoints()
    merged: dict[str, list[dict[str, Any]]] = {}
    for chain, entries in base.items():
        merged[chain] = list(private.get(chain, [])) + list(entries)
    for chain, entries in private.items():
        merged.setdefault(chain, list(entries))
    return merged


def private_summary() -> dict[str, list[str]]:
    """Return which chains have private endpoints configured.

    The API keys themselves are never included, only the host names, so the
    summary is safe to print or log.
    """
    out: dict[str, list[str]] = {}
    for chain, entries in private_endpoints().items():
        hosts = []
        for entry in entries:
            url = entry.get("url", "")
            host = url.split("://")[-1].split("/")[0]
            hosts.append(host)
        out[chain] = hosts
    return out
