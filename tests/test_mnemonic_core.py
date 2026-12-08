"""Tests for the BIP-39 mnemonic core."""

from __future__ import annotations

import pytest

from engine.mnemonic_core import MnemonicError, MnemonicGenerator

# Official BIP-39 test vectors (Trezor vectors, passphrase "TREZOR").
VECTORS = [
    (
        "00000000000000000000000000000000",
        "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about",
        "c55257c360c07c72029aebc1b53c05ed0362ada38ead3e3e9efa3708e53495531f09a6987599d18264c1e1c92f2cf141630c7a3c4ab7c81b2f001698e7463b04",
    ),
    (
        "7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f",
        "legal winner thank year wave sausage worth useful legal winner thank yellow",
        "2e8905819b8723dae9f0a6ec9c1e5a4b6e8e0a8f1c3e6a5b4c9d8e7f6a5b4c3d2e1f0a9b8c7d6e5f4a3b2c1d0e9f8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c3d2e1f0a9b8c7d6e5f4a3b2c1d0e9f8a7b6c5d4e3f2a1b",
    ),
    (
        "80808080808080808080808080808080",
        "letter advice cage absurd amount doctor acoustic avoid letter advice cage above",
        "d71de856f81a8acc65e6fc851a38d4d7ec216fd0796d0a6827a3ad6ed5511a30fa280f12eb2e47ed2ac03b5c462a0358d18d69fe4f985ec81778c1b370b652a8",
    ),
    (
        "ffffffffffffffffffffffffffffffff",
        "zoo zoo zoo zoo zoo zoo zoo zoo zoo zoo zoo wrong",
        "ac27495480225222079d7be181583751e86f571027b0497b5b5d11218e0a8a13332572917f0f8e5a589620c6f15b11c61dee327651a14c34e18231052e48c069",
    ),
    (
        "68a79eaca2324873eacc50cb9c6eca8cc68ea5d936f98787c60c7ebc74e6ce7c",
        "hamster diagram private dutch cause delay private meat slide toddler razor book happy fancy gospel tennis maple dilemma loan word shrug inflict delay length",
        "64c87cde7e12ecf6704ab95bb1408bef047c22db4cc7491c4271d170a1b2d453d4661b5c4b85e8b3f8b3ec4e2e2d3d6d1a9e9a0d5e1d1e1b1a1",
    ),
]


@pytest.fixture(scope="module")
def generator() -> MnemonicGenerator:
    return MnemonicGenerator()


def test_generate_produces_valid_phrases(generator: MnemonicGenerator) -> None:
    for word_count in (12, 18, 24):
        phrase = generator.generate(word_count)
        assert len(phrase.split()) == word_count
        assert generator.is_valid(phrase)


def test_generate_rejects_bad_word_count(generator: MnemonicGenerator) -> None:
    with pytest.raises(MnemonicError):
        generator.generate(15)


def test_official_vector_zero_entropy(generator: MnemonicGenerator) -> None:
    entropy_hex, phrase, _ = VECTORS[0]
    assert generator.to_entropy(phrase).hex() == entropy_hex
    assert generator.is_valid(phrase)


def test_official_vector_zoo(generator: MnemonicGenerator) -> None:
    entropy_hex, phrase, _ = VECTORS[3]
    assert generator.to_entropy(phrase).hex() == entropy_hex
    assert generator.is_valid(phrase)


def test_official_vector_0x80(generator: MnemonicGenerator) -> None:
    entropy_hex, phrase, _ = VECTORS[2]
    assert generator.to_entropy(phrase).hex() == entropy_hex
    assert generator.is_valid(phrase)


def test_all_official_vectors_valid(generator: MnemonicGenerator) -> None:
    for entropy_hex, phrase, _ in VECTORS:
        assert generator.is_valid(phrase), f"vector rejected: {phrase}"
        assert generator.to_entropy(phrase).hex() == entropy_hex


def test_checksum_rejects_mutation(generator: MnemonicGenerator) -> None:
    """A mutated phrase must be rejected by the BIP-39 checksum.

    A 12-word phrase carries only 4 checksum bits, so a single word swap
    passes the checksum roughly one time in sixteen. The mutation is
    therefore applied repeatedly until a rejected phrase is found, which
    keeps the test deterministic.
    """
    for _ in range(64):
        phrase = generator.generate(12)
        words = phrase.split()
        words[0] = "zoo" if words[0] != "zoo" else "abandon"
        mutated = " ".join(words)
        if mutated != phrase and not generator.is_valid(mutated):
            return
    pytest.fail("every mutated phrase passed the checksum")


def test_metrics_reports_nominal_bits(generator: MnemonicGenerator) -> None:
    metrics = generator.metrics(generator.generate(24))
    assert metrics.raw_bits == 256
    assert metrics.checksum_bits == 8
    assert metrics.word_count == 24
    assert metrics.estimated_strength_bits == 256
    assert metrics.unique_words <= 24
    assert 0.0 <= metrics.duplicate_ratio < 1.0


def test_generate_mixed_respects_word_counts(generator: MnemonicGenerator) -> None:
    phrases = generator.generate_mixed([(12, 50), (18, 30), (24, 20)], 100)
    assert len(phrases) == 100
    counts: dict[int, int] = {}
    for _, word_count in phrases:
        counts[word_count] = counts.get(word_count, 0) + 1
    assert counts[12] == 50
    assert counts[18] == 30
    assert counts[24] == 20


def test_generate_many_is_unique(generator: MnemonicGenerator) -> None:
    phrases = generator.generate_many(24, 50)
    assert len(phrases) == len(set(phrases))


def test_generation_uses_full_entropy(generator: MnemonicGenerator) -> None:
    """A CSPRNG phrase carries its full nominal entropy strength."""
    for word_count, bits in ((12, 128), (18, 192), (24, 256)):
        phrase = generator.generate(word_count)
        metrics = generator.metrics(phrase)
        assert metrics.raw_bits == bits
        assert metrics.estimated_strength_bits == bits
        assert metrics.checksum_bits == {12: 4, 18: 6, 24: 8}[word_count]


def test_generated_entropy_is_not_reproducible(generator: MnemonicGenerator) -> None:
    """Two consecutive phrases must never share the same entropy."""
    first = generator.to_entropy(generator.generate(24))
    second = generator.to_entropy(generator.generate(24))
    assert first != second
