"""Deterministic MinHash helpers for near-duplicate source blocks."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

SHINGLE_SIZE = 5
PERMUTATIONS = 128
WORD_RE = re.compile(r"\b\w+\b")


def words(text: str) -> tuple[str, ...]:
    """Normalize text into words used by the fixed shingle scheme."""
    return tuple(WORD_RE.findall(text.lower()))


def signature(tokens: Sequence[str]) -> tuple[int, ...]:
    """Return the 128-permutation MinHash signature for five-word shingles."""
    if len(tokens) < SHINGLE_SIZE:
        return ()
    shingles = tuple(" ".join(tokens[index:index + SHINGLE_SIZE]) for index in range(len(tokens) - SHINGLE_SIZE + 1))
    return tuple(
        min(
            int.from_bytes(
                hashlib.sha1(f"{seed}:{shingle}".encode("utf-8")).digest(),
                "big",
            )
            for shingle in shingles
        )
        for seed in range(PERMUTATIONS)
    )


def estimated_jaccard(left: Sequence[int], right: Sequence[int]) -> float:
    """Estimate Jaccard similarity as the fraction of matching minima."""
    if not left or len(left) != len(right):
        return 0.0
    return sum(a == b for a, b in zip(left, right)) / len(left)
