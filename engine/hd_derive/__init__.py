"""HD wallet derivation for Bitcoin, Ethereum, Tron and Solana."""

from .deriver import (
    COIN_TYPE_BTC,
    COIN_TYPE_ETH,
    COIN_TYPE_SOL,
    COIN_TYPE_TRON,
    PURPOSE_BIP44,
    PURPOSE_BIP49,
    PURPOSE_BIP84,
    PURPOSE_BIP86,
    SOL_ATA_PROGRAM,
    SOL_TOKEN_PROGRAM,
    DerivedAddress,
    DerivationError,
    HDDeriver,
    base58_decode,
    base58_encode,
    tron_address_to_hex,
)

__all__ = [
    "COIN_TYPE_BTC",
    "COIN_TYPE_ETH",
    "COIN_TYPE_SOL",
    "COIN_TYPE_TRON",
    "PURPOSE_BIP44",
    "PURPOSE_BIP49",
    "PURPOSE_BIP84",
    "PURPOSE_BIP86",
    "SOL_ATA_PROGRAM",
    "SOL_TOKEN_PROGRAM",
    "DerivedAddress",
    "DerivationError",
    "HDDeriver",
    "base58_decode",
    "base58_encode",
    "tron_address_to_hex",
]
