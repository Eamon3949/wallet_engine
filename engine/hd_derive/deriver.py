"""HD wallet derivation for Bitcoin, Ethereum, Tron and Solana.

Derivation follows the BIP-44/49/84/86 conventions:

* BIP-44 — legacy P2PKH and EVM accounts
* BIP-49 — nested SegWit (P2SH-P2WPKH)
* BIP-84 — native SegWit (P2WPKH)
* BIP-86 — Taproot (P2TR)

Every derivation entry point accepts a mnemonic phrase and returns one
:class:`DerivedAddress` per requested index, tagged with the chain, the
script purpose and the full derivation path so a hit can be reproduced.

Example:
    >>> from engine.hd_derive.deriver import HDDeriver
    >>> d = HDDeriver()
    >>> addrs = d.derive_bitcoin("legal winner thank year wave sausage worth useful legal winner thank yellow")
    >>> addrs[0].path
    "m/44'/0'/0'/0/0"
"""

from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from bip_utils import (
    Bip44,
    Bip44Changes,
    Bip44Coins,
    Bip49,
    Bip49Coins,
    Bip84,
    Bip84Coins,
    Bip86,
    Bip86Coins,
)

#: Derivation purposes supported by the engine.
PURPOSE_BIP44 = 44
PURPOSE_BIP49 = 49
PURPOSE_BIP84 = 84
PURPOSE_BIP86 = 86

#: Coin type identifiers from the BIP-44 registry.
COIN_TYPE_BTC = 0
COIN_TYPE_ETH = 60
COIN_TYPE_TRON = 195
COIN_TYPE_SOL = 501

#: Solana associated-token-account program and SPL token program ids.
SOL_TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
SOL_ATA_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


class DerivationError(RuntimeError):
    """Raised when a phrase or derivation parameter is invalid."""


@dataclass(frozen=True)
class DerivedAddress:
    """A single derived address with full provenance.

    Attributes:
        chain: Chain identifier (``btc``, ``eth``, ``tron``, ``sol``).
        address: The encoded address string.
        script_type: Address format, e.g. ``p2pkh``, ``p2wpkh``, ``p2tr``.
        path: Full BIP-32 derivation path.
        purpose: BIP-43/44 purpose number.
        account: BIP-44 account index.
        index: Address index within the change branch.
    """

    chain: str
    address: str
    script_type: str
    path: str
    purpose: int
    account: int = 0
    index: int = 0

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-serialisable representation."""
        return {
            "chain": self.chain,
            "address": self.address,
            "script_type": self.script_type,
            "path": self.path,
            "purpose": self.purpose,
            "account": self.account,
            "index": self.index,
        }


def base58_decode(text: str) -> bytes:
    """Decode a base58 string into bytes.

    Args:
        text: Base58-encoded string.

    Returns:
        The decoded bytes.

    Raises:
        DerivationError: If the string contains an invalid character.
    """
    number = 0
    for char in text:
        index = _B58_ALPHABET.find(char)
        if index < 0:
            raise DerivationError(f"invalid base58 character {char!r}")
        number = number * 58 + index
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    padding = len(text) - len(text.lstrip("1"))
    return b"\x00" * padding + body


def base58_encode(data: bytes) -> str:
    """Encode bytes as a base58 string."""
    number = int.from_bytes(data, "big")
    out = ""
    while number > 0:
        number, rem = divmod(number, 58)
        out = _B58_ALPHABET[rem] + out
    padding = len(data) - len(data.lstrip(b"\x00"))
    return "1" * padding + out


def tron_address_to_hex(address: str) -> str:
    """Convert a Tron base58 address into its 41-prefixed hex form.

    TronGrid's HTTP API expects the hexadecimal representation rather than the
    base58check string, so every Tron address is converted before probing.

    Example:
        >>> tron_address_to_hex("TJRabPrwbZy45sbavfcjinPJC18kjpRTv8")
        '41f28b5f10a75b5c14cd392282caacf713ee3a1b'
    """
    raw = base58_decode(address)
    if len(raw) != 25:
        raise DerivationError(f"unexpected Tron address length {len(raw)}")
    return raw.hex()


class HDDeriver:
    """Derives addresses for the supported chains from BIP-39 phrases.

    The deriver keeps a small seed cache so that consecutive calls for the
    same phrase do not re-run the PBKDF2 stretch.

    Example:
        >>> d = HDDeriver()
        >>> out = d.derive_all(
        ...     "legal winner thank year wave sausage worth useful legal winner thank yellow",
        ...     gap_limit=1,
        ... )
        >>> {a.chain for a in out}
        {'btc', 'eth', 'tron', 'sol'}
    """

    def __init__(self, passphrase: str = "") -> None:
        self.passphrase = passphrase
        self._seed_cache: dict[str, bytes] = {}

    # -- seed handling ----------------------------------------------------

    def seed(self, phrase: str) -> bytes:
        """Return the 64-byte BIP-39 seed for a phrase, memoised.

        The seed is derived with PBKDF2-HMAC-SHA512 as specified by BIP-39:
        the password is the NFKD-normalised mnemonic, the salt is
        ``"mnemonic" + passphrase``, and the iteration count is 2048.

        Args:
            phrase: BIP-39 mnemonic phrase.

        Returns:
            The 64-byte seed.
        """
        key = phrase.strip().lower() + "|" + self.passphrase
        cached = self._seed_cache.get(key)
        if cached is None:
            cached = self._derive_seed(phrase.strip().lower(), self.passphrase)
            self._seed_cache[key] = cached
        return cached

    @staticmethod
    def _derive_seed(phrase: str, passphrase: str) -> bytes:
        """Derive a BIP-39 seed from a phrase and an optional passphrase."""
        password = unicodedata.normalize("NFKD", phrase).encode("utf-8")
        salt = unicodedata.normalize("NFKD", "mnemonic" + passphrase).encode("utf-8")
        return hashlib.pbkdf2_hmac("sha512", password, salt, 2048, dklen=64)

    # -- per-chain derivation --------------------------------------------

    def derive_bitcoin(
        self,
        phrase: str,
        gap_limit: int = 100,
        purposes: Sequence[int] = (PURPOSE_BIP44, PURPOSE_BIP49, PURPOSE_BIP84, PURPOSE_BIP86),
        account: int = 0,
    ) -> list[DerivedAddress]:
        """Derive Bitcoin addresses across the requested script purposes.

        Args:
            phrase: BIP-39 mnemonic phrase.
            gap_limit: Number of consecutive addresses per purpose.
            purposes: Purpose numbers to derive (44, 49, 84, 86).
            account: BIP-44 account index.

        Returns:
            A list of :class:`DerivedAddress` records.

        Raises:
            DerivationError: If a purpose is unsupported or ``gap_limit`` is
                not positive.
        """
        if gap_limit <= 0:
            raise DerivationError("gap_limit must be positive")
        seed = self.seed(phrase)
        out: list[DerivedAddress] = []

        for purpose in purposes:
            if purpose == PURPOSE_BIP44:
                ctx = Bip44.FromSeed(seed, Bip44Coins.BITCOIN).Purpose().Coin().Account(account).Change(Bip44Changes.CHAIN_EXT)
                script = "p2pkh"
            elif purpose == PURPOSE_BIP49:
                ctx = Bip49.FromSeed(seed, Bip49Coins.BITCOIN).Purpose().Coin().Account(account).Change(Bip44Changes.CHAIN_EXT)
                script = "p2sh-p2wpkh"
            elif purpose == PURPOSE_BIP84:
                ctx = Bip84.FromSeed(seed, Bip84Coins.BITCOIN).Purpose().Coin().Account(account).Change(Bip44Changes.CHAIN_EXT)
                script = "p2wpkh"
            elif purpose == PURPOSE_BIP86:
                ctx = Bip86.FromSeed(seed, Bip86Coins.BITCOIN).Purpose().Coin().Account(account).Change(Bip44Changes.CHAIN_EXT)
                script = "p2tr"
            else:
                raise DerivationError(f"unsupported Bitcoin purpose {purpose}")

            for index in range(gap_limit):
                address = ctx.AddressIndex(index).PublicKey().ToAddress()
                out.append(
                    DerivedAddress(
                        chain="btc",
                        address=address,
                        script_type=script,
                        path=f"m/{purpose}'/0'/{account}'/0/{index}",
                        purpose=purpose,
                        account=account,
                        index=index,
                    )
                )
        return out

    def derive_ethereum(
        self,
        phrase: str,
        gap_limit: int = 100,
        account: int = 0,
        change: bool = False,
    ) -> list[DerivedAddress]:
        """Derive Ethereum (and EVM-compatible) addresses.

        Args:
            phrase: BIP-39 mnemonic phrase.
            gap_limit: Number of consecutive addresses.
            account: BIP-44 account index.
            change: Derive the ``/1`` change branch instead of ``/0``.

        Returns:
            A list of :class:`DerivedAddress` records.
        """
        if gap_limit <= 0:
            raise DerivationError("gap_limit must be positive")
        seed = self.seed(phrase)
        branch = Bip44Changes.CHAIN_CHANGE if change else Bip44Changes.CHAIN_EXT
        ctx = (
            Bip44.FromSeed(seed, Bip44Coins.ETHEREUM)
            .Purpose()
            .Coin()
            .Account(account)
            .Change(branch)
        )
        out: list[DerivedAddress] = []
        for index in range(gap_limit):
            address = ctx.AddressIndex(index).PublicKey().ToAddress()
            out.append(
                DerivedAddress(
                    chain="eth",
                    address=address.lower(),
                    script_type="eoa",
                    path=f"m/44'/60'/{account}'/{1 if change else 0}/{index}",
                    purpose=PURPOSE_BIP44,
                    account=account,
                    index=index,
                )
            )
        return out

    def derive_tron(
        self,
        phrase: str,
        gap_limit: int = 100,
        account: int = 0,
        change: bool = False,
    ) -> list[DerivedAddress]:
        """Derive Tron (TRC-20) addresses.

        Args:
            phrase: BIP-39 mnemonic phrase.
            gap_limit: Number of consecutive addresses.
            account: BIP-44 account index.
            change: Derive the ``/1`` change branch instead of ``/0``.

        Returns:
            A list of :class:`DerivedAddress` records.
        """
        if gap_limit <= 0:
            raise DerivationError("gap_limit must be positive")
        seed = self.seed(phrase)
        branch = Bip44Changes.CHAIN_CHANGE if change else Bip44Changes.CHAIN_EXT
        ctx = (
            Bip44.FromSeed(seed, Bip44Coins.TRON)
            .Purpose()
            .Coin()
            .Account(account)
            .Change(branch)
        )
        out: list[DerivedAddress] = []
        for index in range(gap_limit):
            address = ctx.AddressIndex(index).PublicKey().ToAddress()
            out.append(
                DerivedAddress(
                    chain="tron",
                    address=address,
                    script_type="tron-base58",
                    path=f"m/44'/195'/{account}'/{1 if change else 0}/{index}",
                    purpose=PURPOSE_BIP44,
                    account=account,
                    index=index,
                )
            )
        return out

    def derive_solana(
        self,
        phrase: str,
        gap_limit: int = 100,
        account: int = 0,
        change: bool = False,
    ) -> list[DerivedAddress]:
        """Derive Solana addresses.

        Args:
            phrase: BIP-39 mnemonic phrase.
            gap_limit: Number of consecutive addresses.
            account: BIP-44 account index.
            change: Derive the ``/1`` change branch instead of ``/0``.

        Returns:
            A list of :class:`DerivedAddress` records.
        """
        if gap_limit <= 0:
            raise DerivationError("gap_limit must be positive")
        seed = self.seed(phrase)
        branch = Bip44Changes.CHAIN_CHANGE if change else Bip44Changes.CHAIN_EXT
        ctx = (
            Bip44.FromSeed(seed, Bip44Coins.SOLANA)
            .Purpose()
            .Coin()
            .Account(account)
            .Change(branch)
        )
        out: list[DerivedAddress] = []
        for index in range(gap_limit):
            address = ctx.AddressIndex(index).PublicKey().ToAddress()
            out.append(
                DerivedAddress(
                    chain="sol",
                    address=address,
                    script_type="solana-ed25519",
                    path=f"m/44'/501'/{account}'/{1 if change else 0}/{index}",
                    purpose=PURPOSE_BIP44,
                    account=account,
                    index=index,
                )
            )
        return out

    def derive_all(
        self,
        phrase: str,
        gap_limit: int = 100,
        chains: Sequence[str] = ("btc", "eth", "tron", "sol"),
        btc_purposes: Sequence[int] = (PURPOSE_BIP44, PURPOSE_BIP49, PURPOSE_BIP84, PURPOSE_BIP86),
    ) -> list[DerivedAddress]:
        """Derive addresses for every requested chain in one call.

        Args:
            phrase: BIP-39 mnemonic phrase.
            gap_limit: Addresses per path.
            chains: Chain identifiers to include.
            btc_purposes: Bitcoin script purposes to include.

        Returns:
            The combined list of derived addresses.

        Raises:
            DerivationError: If an unknown chain identifier is requested.
        """
        out: list[DerivedAddress] = []
        for chain in chains:
            key = chain.strip().lower()
            if key == "btc":
                out.extend(self.derive_bitcoin(phrase, gap_limit, btc_purposes))
            elif key == "eth":
                out.extend(self.derive_ethereum(phrase, gap_limit))
            elif key == "tron":
                out.extend(self.derive_tron(phrase, gap_limit))
            elif key == "sol":
                out.extend(self.derive_solana(phrase, gap_limit))
            else:
                raise DerivationError(f"unknown chain {chain!r}")
        return out
