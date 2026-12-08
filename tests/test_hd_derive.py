"""Tests for HD derivation across the supported chains."""

from __future__ import annotations

import pytest

from engine.hd_derive import DerivedAddress, HDDeriver, DerivationError, base58_decode, base58_encode
from engine.balance_probe.probers import SolProber

# The canonical BIP-39 test phrase from the Trezor vectors.
TEST_PHRASE = (
    "abandon abandon abandon abandon abandon abandon abandon abandon "
    "abandon abandon abandon about"
)


@pytest.fixture(scope="module")
def deriver() -> HDDeriver:
    return HDDeriver()


def test_btc_legacy_address_matches_reference(deriver: HDDeriver) -> None:
    addresses = deriver.derive_bitcoin(TEST_PHRASE, gap_limit=1, purposes=(44,))
    assert addresses[0].address == "1LqBGSKuX5yYUonjxT5qGfpUsXKYYWeabA"
    assert addresses[0].path == "m/44'/0'/0'/0/0"
    assert addresses[0].script_type == "p2pkh"


def test_btc_segwit_address_matches_reference(deriver: HDDeriver) -> None:
    addresses = deriver.derive_bitcoin(TEST_PHRASE, gap_limit=1, purposes=(84,))
    assert addresses[0].address == "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu"
    assert addresses[0].script_type == "p2wpkh"
    assert addresses[0].path == "m/84'/0'/0'/0/0"


def test_btc_taproot_address_matches_reference(deriver: HDDeriver) -> None:
    addresses = deriver.derive_bitcoin(TEST_PHRASE, gap_limit=1, purposes=(86,))
    assert addresses[0].address == "bc1p5cyxnuxmeuwuvkwfem96lqzszd02n6xdcjrs20cac6yqjjwudpxqkedrcr"
    assert addresses[0].script_type == "p2tr"
    assert addresses[0].path == "m/86'/0'/0'/0/0"


def test_eth_address_matches_reference(deriver: HDDeriver) -> None:
    addresses = deriver.derive_ethereum(TEST_PHRASE, gap_limit=1)
    assert addresses[0].address == "0x9858effd232b4033e47d90003d41ec34ecaeda94"
    assert addresses[0].path == "m/44'/60'/0'/0/0"


def test_tron_address_matches_reference(deriver: HDDeriver) -> None:
    """The reference address was verified against TronGrid's ``/v1/accounts``,
    which returned live account data for it."""
    addresses = deriver.derive_tron(TEST_PHRASE, gap_limit=1)
    assert addresses[0].address == "TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH"
    assert addresses[0].path == "m/44'/195'/0'/0/0"


def test_solana_address_matches_reference(deriver: HDDeriver) -> None:
    """The reference address was verified against a live Solana RPC node,
    which returned account data for it."""
    addresses = deriver.derive_solana(TEST_PHRASE, gap_limit=1)
    assert addresses[0].address == "B9sVeu4rJU12oUrUtzjc6BSNuEXdfvurZkdcaTVkP2LY"
    assert addresses[0].path == "m/44'/501'/0'/0/0"


def test_gap_limit_controls_address_count(deriver: HDDeriver) -> None:
    addresses = deriver.derive_ethereum(TEST_PHRASE, gap_limit=20)
    assert len(addresses) == 20
    assert addresses[-1].path == "m/44'/60'/0'/0/19"


def test_derive_all_covers_every_chain(deriver: HDDeriver) -> None:
    addresses = deriver.derive_all(TEST_PHRASE, gap_limit=1)
    chains = {a.chain for a in addresses}
    assert chains == {"btc", "eth", "tron", "sol"}
    # 1 BTC purpose x 4 + 1 each for eth/tron/sol.
    assert len(addresses) == 7


def test_derive_all_rejects_unknown_chain(deriver: HDDeriver) -> None:
    with pytest.raises(DerivationError):
        deriver.derive_all(TEST_PHRASE, gap_limit=1, chains=["dogecoin"])


def test_base58_roundtrip() -> None:
    raw = bytes(range(25))
    assert base58_decode(base58_encode(raw)) == raw


def test_sol_ata_derivation_matches_solders_reference() -> None:
    """The reference value is the one produced by ``solders``.

    Solana program derived addresses use SHA-256, not Keccak-256; the
    reference below was generated with ``solders.pubkey.Pubkey
    .find_program_address`` and independently verified against a live
    ``getMultipleAccounts`` call.
    """
    owner = "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"
    mint = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
    assert SolProber.derive_ata(owner, mint) == "CyBjGpte4Npi5zNkdtWumPxVW4kpMR8BuFSbA587xZES"


def test_sol_ata_derivation_is_stable_across_calls() -> None:
    owner = "B9sVeu4rJU12oUrUtzjc6BSNuEXdfvurZkdcaTVkP2LY"
    mint = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
    first = SolProber.derive_ata(owner, mint)
    second = SolProber.derive_ata(owner, mint)
    assert first == second
    assert first.startswith("2") or first[0].isalpha()
