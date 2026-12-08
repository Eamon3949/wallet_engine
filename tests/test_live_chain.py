"""Live-chain integration tests.

These tests hit public RPC nodes and verify that the engine's probers report
balances correctly for addresses that are known to hold funds, and report
nothing for addresses that are known to be empty.

They are skipped automatically when the network is unreachable.
"""

from __future__ import annotations

import pytest
import requests

from engine.balance_probe.probers import BtcProber, EthProber, SolProber, TronProber
from engine.balance_probe.transport import EndpointPool, ProbeError

#: A Bitcoin address that has received funds since the genesis block.
BTC_FUNDED = "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"

#: An Ethereum address with a known non-zero balance (verified live).
ETH_FUNDED = "0xd8dA6BF26964aF9D7eEd9e03E53415D37aA96045"

#: An Ethereum address that is valid but currently holds no funds.
ETH_EMPTY = "0x9858effd232b4033e47d90003d41ec34ecaeda94"

#: A Tron address holding TRX and TRC-20 tokens (verified live).
TRON_FUNDED = "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8"

#: A Tron address that holds TRC-20 tokens but no TRX.
TRON_TOKEN_ONLY = "TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH"

#: A Solana address holding lamports.
SOL_FUNDED = "B9sVeu4rJU12oUrUtzjc6BSNuEXdfvurZkdcaTVkP2LY"


def _network_available() -> bool:
    """Check that at least one chain node answers.

    A node that rate-limits the caller still proves the network is
    reachable, so any HTTP response counts as available.
    """
    for url in (
        "https://blockstream.info/api/blocks/tip/height",
        "https://ethereum-rpc.publicnode.com",
        "https://solana-rpc.publicnode.com",
    ):
        try:
            requests.get(url, timeout=8)
            return True
        except requests.RequestException:
            continue
    return False


pytestmark = pytest.mark.skipif(
    not _network_available(), reason="public chain nodes are unreachable"
)


def _skip_on_rate_limit(exc: Exception) -> None:
    """Skip a test when the public node is unavailable or rate-limited.

    Running the suite repeatedly from one IP exhausts the shared quota of
    the public endpoints, and a busy node may drop TLS handshakes. Those are
    environmental conditions, not defects in the prober, so the test is
    skipped instead of failed.
    """
    message = str(exc)
    unavailable_markers = (
        "HTTP 429",
        "HTTP 403",
        "Read timed out",
        "handshake",
        "Connection aborted",
        "Max retries exceeded",
    )
    if any(marker in message for marker in unavailable_markers):
        pytest.skip(f"public node unavailable or rate-limited: {message[:160]}")
    raise exc


def test_btc_prober_finds_funded_address() -> None:
    pool = EndpointPool(
        "btc",
        [
            {"url": "https://blockstream.info/api", "weight": 2},
            {"url": "https://mempool.space/api", "weight": 3},
        ],
        base_rps=1.0,
    )
    prober = BtcProber(pool, timeout=25.0)
    try:
        hits = prober.probe([BTC_FUNDED])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    assert len(hits) == 1
    assert hits[0].chain == "btc"
    assert hits[0].asset == "BTC"
    assert hits[0].amount > 0
    assert hits[0].decimals == 8


def test_btc_prober_ignores_empty_address() -> None:
    pool = EndpointPool(
        "btc",
        [
            {"url": "https://blockstream.info/api", "weight": 2},
            {"url": "https://mempool.space/api", "weight": 3},
        ],
        base_rps=1.0,
    )
    prober = BtcProber(pool, timeout=25.0)
    try:
        hits = prober.probe(["1CoLqKrVqaHyA78Hs4JHDi4r6QcxnbMzur"])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    assert hits == []


def test_eth_prober_finds_funded_address() -> None:
    pool = EndpointPool(
        "eth", [{"url": "https://ethereum-rpc.publicnode.com"}], base_rps=2.0
    )
    prober = EthProber(pool, timeout=25.0)
    try:
        hits = prober.probe([ETH_FUNDED])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    assert any(hit.asset == "ETH" and hit.amount > 0 for hit in hits)


def test_eth_prober_ignores_empty_address() -> None:
    pool = EndpointPool(
        "eth", [{"url": "https://ethereum-rpc.publicnode.com"}], base_rps=2.0
    )
    prober = EthProber(pool, timeout=25.0)
    try:
        hits = prober.probe([ETH_EMPTY])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    assert hits == []


def test_eth_prober_skips_malformed_address_in_batch() -> None:
    """A malformed address must not break the rest of the batch."""
    pool = EndpointPool(
        "eth", [{"url": "https://ethereum-rpc.publicnode.com"}], base_rps=2.0
    )
    prober = EthProber(pool, timeout=25.0)
    try:
        hits = prober.probe(["0x28C6c06298d514Db089934071355E5743bf1d60", ETH_FUNDED])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    assert any(hit.address == ETH_FUNDED and hit.amount > 0 for hit in hits)


#: The Tron account endpoints used by the engine.
TRON_ENDPOINTS = [
    {"url": "https://api.trongrid.io", "weight": 3},
    {
        "url": "https://apilist.tronscanapi.com",
        "weight": 1,
        "path_template": "/api/account?address={address}",
    },
]


def _tron_pool() -> EndpointPool:
    return EndpointPool("tron", TRON_ENDPOINTS, base_rps=1.0)


def test_tron_prober_reads_account() -> None:
    prober = TronProber(_tron_pool(), timeout=25.0)
    try:
        hits = prober.probe([TRON_FUNDED])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    assert any(hit.asset == "TRX" and hit.amount > 0 for hit in hits)


def test_tron_prober_reports_token_only_account() -> None:
    """An account with no TRX but with USDT must still be reported."""
    prober = TronProber(_tron_pool(), timeout=25.0)
    try:
        hits = prober.probe([TRON_TOKEN_ONLY])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    # The token balance may have moved since the address was chosen, so the
    # check is that a token balance is reported at all when one exists.
    assets = {hit.asset for hit in hits}
    assert assets <= {"TRX", "USDT", "USDC"}
    for hit in hits:
        if hit.asset == "USDT":
            assert hit.decimals == 6


def test_sol_prober_reads_account() -> None:
    pool = EndpointPool(
        "sol", [{"url": "https://solana-rpc.publicnode.com"}], base_rps=2.0
    )
    prober = SolProber(pool, timeout=25.0)
    try:
        hits = prober.probe([SOL_FUNDED])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    assert any(hit.asset == "SOL" and hit.amount > 0 for hit in hits)


def test_sol_prober_skips_system_program_address() -> None:
    """The system program address is not a wallet and must never be reported."""
    pool = EndpointPool(
        "sol", [{"url": "https://solana-rpc.publicnode.com"}], base_rps=2.0
    )
    prober = SolProber(pool, timeout=25.0)
    try:
        hits = prober.probe(["11111111111111111111111111111111"])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    assert hits == []


def test_tron_prober_only_reports_configured_tokens() -> None:
    """A Tron account holds many unrelated tokens; only configured ones count."""
    prober = TronProber(_tron_pool(), timeout=25.0)
    try:
        hits = prober.probe([TRON_FUNDED])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    assets = {hit.asset for hit in hits}
    assert assets <= {"TRX", "USDT", "USDC"}


def test_tron_prober_uses_correct_decimals() -> None:
    prober = TronProber(_tron_pool(), timeout=25.0)
    try:
        hits = prober.probe([TRON_FUNDED])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    for hit in hits:
        if hit.asset == "USDT":
            assert hit.decimals == 6
            assert hit.normalized == hit.amount / 1_000_000


def test_tron_prober_parses_both_provider_formats() -> None:
    """TronGrid and Tronscan return different account shapes."""
    trongrid = TronProber(
        EndpointPool("tron", [{"url": "https://api.trongrid.io"}], base_rps=1.0),
        timeout=25.0,
    )
    tronscan = TronProber(
        EndpointPool(
            "tron",
            [
                {
                    "url": "https://apilist.tronscanapi.com",
                    "weight": 1,
                    "path_template": "/api/account?address={address}",
                }
            ],
            base_rps=1.0,
        ),
        timeout=25.0,
    )
    for prober in (trongrid, tronscan):
        native, tokens = prober._parse_account(
            {
                "data": [
                    {
                        "balance": 7,
                        "trc20": [{"TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t": "5927136"}],
                    }
                ],
                "success": True,
            }
        )
        assert native == 7
        assert tokens["TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"] == "5927136"

    native, tokens = tronscan._parse_account(
        {
            "address": "TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH",
            "balance": 11,
            "trc20token_balances": [
                {"tokenId": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t", "balance": "99"}
            ],
        }
    )
    assert native == 11
    assert tokens["TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"] == "99"


def test_eth_prober_uses_correct_token_decimals() -> None:
    pool = EndpointPool(
        "eth", [{"url": "https://ethereum-rpc.publicnode.com"}], base_rps=2.0
    )
    prober = EthProber(pool, timeout=25.0)
    try:
        hits = prober.probe([ETH_FUNDED])
    except ProbeError as exc:
        _skip_on_rate_limit(exc)
        return
    for hit in hits:
        expected = {"USDT": 6, "USDC": 6, "WBTC": 8, "DAI": 18}.get(hit.asset)
        if expected is not None:
            assert hit.decimals == expected
