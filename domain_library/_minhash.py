"""Deterministic MinHash helpers for near-duplicate source blocks."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Sequence
from operator import methodcaller

SHINGLE_SIZE = 5
PERMUTATIONS = 128
WORD_RE = re.compile(r"\b\w+\b")
# Permutation `seed` hashes the UTF-8 bytes of f"{seed}:{shingle}".
_SEED_PREFIXES = tuple(f"{seed}:".encode("utf-8") for seed in range(PERMUTATIONS))
_DIGEST = methodcaller("digest")


def words(text: str) -> tuple[str, ...]:
    """Normalize text into words used by the fixed shingle scheme."""
    return tuple(WORD_RE.findall(text.lower()))


def shingles(tokens: Sequence[str]) -> frozenset[bytes]:
    """The distinct five-word shingles of `tokens`, UTF-8 encoded; empty below five words."""
    return frozenset(" ".join(tokens[index:index + SHINGLE_SIZE]).encode("utf-8") for index in range(len(tokens) - SHINGLE_SIZE + 1))


def signature(block_shingles: Collection[bytes], seeds: slice = slice(None)) -> tuple[int, ...]:
    """Return the MinHash signature of distinct shingles over `seeds` of the 128 permutations (all by
    default); () when there are none.

    Each value is the minimum over shingles of sha1(f"{seed}:{shingle}") read as a big-endian integer.
    Equal-length digests order as bytes exactly as those integers do, so only each minimum is converted.
    """
    if not block_shingles:
        return ()
    return tuple(
        int.from_bytes(min(map(_DIGEST, map(hashlib.sha1, map(prefix.__add__, block_shingles)))), "big")
        for prefix in _SEED_PREFIXES[seeds]
    )


def estimated_jaccard(left: Sequence[int], right: Sequence[int]) -> float:
    """Estimate Jaccard similarity as the fraction of matching minima."""
    if not left or len(left) != len(right):
        return 0.0
    return sum(a == b for a, b in zip(left, right)) / len(left)
