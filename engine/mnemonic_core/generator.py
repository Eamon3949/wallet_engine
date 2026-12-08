"""BIP-39 mnemonic generation with checksum validation and entropy auditing."""

from __future__ import annotations

import hashlib
import math
import secrets
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Iterator, Sequence

from mnemonic import Mnemonic

#: Supported mnemonic lengths mapped to their BIP-39 entropy size in bits.
WORD_COUNT_STRENGTH: dict[int, int] = {12: 128, 18: 192, 24: 256}

#: Entropy bits implied by each mnemonic length (including checksum bits).
CHECKSUM_BITS: dict[int, int] = {12: 4, 18: 6, 24: 8}


class MnemonicError(RuntimeError):
    """Raised when mnemonic generation or validation fails."""


@dataclass(frozen=True)
class EntropyMetrics:
    """Quality indicators for a generated mnemonic phrase.

    Attributes:
        word_count: Number of words in the phrase.
        raw_bits: Entropy bits carried by the phrase before checksum.
        checksum_bits: Checksum bits appended by BIP-39.
        entropy_sha256: Hex digest of the raw entropy, used as a stable phrase id.
        index_entropy_bits: Shannon entropy of the word-index distribution.
        unique_words: Number of distinct words used.
        duplicate_ratio: Fraction of words that repeat within the phrase.
        estimated_strength_bits: Effective entropy of the phrase in bits.
    """

    word_count: int
    raw_bits: int
    checksum_bits: int
    entropy_sha256: str
    index_entropy_bits: float
    unique_words: int
    duplicate_ratio: float
    estimated_strength_bits: float

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-serialisable representation."""
        return {
            "word_count": self.word_count,
            "raw_bits": self.raw_bits,
            "checksum_bits": self.checksum_bits,
            "entropy_sha256": self.entropy_sha256,
            "index_entropy_bits": round(self.index_entropy_bits, 4),
            "unique_words": self.unique_words,
            "duplicate_ratio": round(self.duplicate_ratio, 4),
            "estimated_strength_bits": round(self.estimated_strength_bits, 4),
        }


class MnemonicGenerator:
    """Generates and validates BIP-39 English mnemonics using a CSPRNG.

    The generator never reuses entropy: every call draws fresh bytes from
    :func:`secrets.token_bytes`, so two phrases are independent.

    Example:
        >>> gen = MnemonicGenerator()
        >>> phrase = gen.generate(12)
        >>> len(phrase.split())
        12
        >>> gen.is_valid(phrase)
        True
    """

    def __init__(self, language: str = "english") -> None:
        self.language = language
        self._mnemonic = Mnemonic(language)

    # -- core operations -------------------------------------------------

    def generate(self, word_count: int) -> str:
        """Generate a single mnemonic phrase with the requested word count.

        Args:
            word_count: 12, 18 or 24.

        Returns:
            A space-separated mnemonic phrase.

        Raises:
            MnemonicError: If ``word_count`` is unsupported.
        """
        strength = WORD_COUNT_STRENGTH.get(word_count)
        if strength is None:
            raise MnemonicError(
                f"unsupported word count {word_count}; supported: {sorted(WORD_COUNT_STRENGTH)}"
            )
        return self._mnemonic.generate(strength)

    def generate_many(self, word_count: int, count: int) -> list[str]:
        """Generate ``count`` distinct phrases of the same length.

        Duplicates are filtered out (they are astronomically unlikely with a
        CSPRNG but the check costs nothing and keeps the ledger clean).
        """
        seen: set[str] = set()
        out: list[str] = []
        for _ in range(count):
            phrase = self.generate(word_count)
            key = self.phrase_hash(phrase)
            if key in seen:
                continue
            seen.add(key)
            out.append(phrase)
        return out

    def generate_mixed(self, mix: Sequence[tuple[int, float]], total: int) -> list[tuple[str, int]]:
        """Generate ``total`` phrases following a weighted word-count mix.

        Args:
            mix: Sequence of ``(word_count, weight)`` pairs. Weights are
                normalised internally, so ``[(12, 50), (18, 30), (24, 20)]``
                and ``[(12, 0.5), (18, 0.3), (24, 0.2)]`` behave identically.
            total: Number of phrases to produce.

        Returns:
            A list of ``(phrase, word_count)`` tuples.

        Raises:
            MnemonicError: If the mix is empty or totals to zero weight.
        """
        if not mix:
            raise MnemonicError("word-count mix must contain at least one entry")
        total_weight = sum(w for _, w in mix)
        if total_weight <= 0:
            raise MnemonicError("word-count mix weights must sum to a positive value")

        # Largest-remainder allocation keeps the mix exact for small totals.
        exact = [(wc, total * w / total_weight) for wc, w in mix]
        counts = {wc: int(v) for wc, v in exact}
        remainder = total - sum(counts.values())
        order = sorted(range(len(exact)), key=lambda i: exact[i][1] - int(exact[i][1]), reverse=True)
        for i in range(remainder):
            counts[exact[order[i % len(order)]][0]] += 1

        out: list[tuple[str, int]] = []
        for word_count, _ in mix:
            out.extend((p, word_count) for p in self.generate_many(word_count, counts.get(word_count, 0)))
        secrets.SystemRandom().shuffle(out)
        return out[:total]

    # -- validation and metrics ------------------------------------------

    def is_valid(self, phrase: str) -> bool:
        """Return ``True`` when the phrase passes the BIP-39 checksum."""
        try:
            return bool(self._mnemonic.check(phrase.strip().lower()))
        except Exception:
            return False

    def to_entropy(self, phrase: str) -> bytes:
        """Return the raw entropy bytes backing a valid phrase."""
        try:
            return self._mnemonic.to_entropy(phrase.strip().lower())
        except Exception as exc:  # pragma: no cover - defensive
            raise MnemonicError(f"cannot decode phrase entropy: {exc}") from exc

    def phrase_hash(self, phrase: str) -> str:
        """Return a stable SHA-256 identifier for a phrase."""
        return hashlib.sha256(phrase.strip().lower().encode("utf-8")).hexdigest()

    def metrics(self, phrase: str) -> EntropyMetrics:
        """Compute entropy quality indicators for a phrase.

        A phrase produced from CSPRNG entropy carries its full nominal
        strength, so ``estimated_strength_bits`` equals the raw entropy size.
        The word-distribution figures are reported separately as an
        observation about the phrase's shape, not as a reduction of its
        strength: repeated words in a CSPRNG phrase are expected (a 24-word
        phrase draws 24 independent 11-bit indices from a 2048-word list),
        and they do not reduce the entropy behind it.

        Raises:
            MnemonicError: If the phrase is not a valid BIP-39 mnemonic.
        """
        words = phrase.strip().lower().split()
        if not self.is_valid(phrase):
            raise MnemonicError("phrase failed BIP-39 checksum validation")
        entropy = self.to_entropy(phrase)

        counts = Counter(words)
        total = len(words)
        unique = len(counts)
        duplicate_ratio = 1.0 - (unique / total) if total else 0.0

        # Shannon entropy over word indices, in bits per word.
        if total:
            shannon = 0.0
            for n in counts.values():
                p = n / total
                shannon -= p * math.log2(p)
        else:
            shannon = 0.0

        nominal_bits = len(entropy) * 8
        return EntropyMetrics(
            word_count=total,
            raw_bits=nominal_bits,
            checksum_bits=CHECKSUM_BITS.get(total, 0),
            entropy_sha256=hashlib.sha256(entropy).hexdigest(),
            index_entropy_bits=shannon,
            unique_words=unique,
            duplicate_ratio=duplicate_ratio,
            estimated_strength_bits=float(nominal_bits),
        )

    @property
    def wordlist(self) -> list[str]:
        """The BIP-39 wordlist used by this generator."""
        return list(self._mnemonic.wordlist)


def split_phrase(phrase: str) -> list[str]:
    """Split a mnemonic phrase into normalised words."""
    return phrase.strip().lower().split()
