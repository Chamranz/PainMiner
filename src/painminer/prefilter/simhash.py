"""64-bit SimHash over word 3-shingles + banded index for near-duplicate lookup.

With max distance d=3 and 4 bands of 16 bits, any pair within distance 3 shares at least
one identical band (pigeonhole), so candidates come from band buckets only.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict

WORD_RE = re.compile(r"[\wё]+", re.I)
PLACEHOLDER_RE = re.compile(r"\[[^\]]{1,40}\]")
MASK64 = (1 << 64) - 1


def _h64(s: str) -> int:
    return int.from_bytes(hashlib.blake2b(s.encode(), digest_size=8).digest(), "big")


def to_signed(v: int) -> int:
    return v - (1 << 64) if v >= (1 << 63) else v


def to_unsigned(v: int) -> int:
    return v & MASK64


def simhash64(text: str, shingle: int = 3) -> int:
    """Unsigned 64-bit SimHash. Placeholders like [ИМЯ] are ignored as tokens."""
    words = WORD_RE.findall(PLACEHOLDER_RE.sub(" ", text).lower())
    if not words:
        return 0
    grams = [" ".join(words[i : i + shingle]) for i in range(max(1, len(words) - shingle + 1))]
    acc = [0] * 64
    for g in grams:
        h = _h64(g)
        for bit in range(64):
            acc[bit] += 1 if (h >> bit) & 1 else -1
    out = 0
    for bit in range(64):
        if acc[bit] > 0:
            out |= 1 << bit
    return out


def hamming(a: int, b: int) -> int:
    return (to_unsigned(a) ^ to_unsigned(b)).bit_count()


class SimHashIndex:
    BANDS = 4
    BAND_BITS = 16

    def __init__(self, max_distance: int = 3):
        if max_distance >= self.BANDS:
            raise ValueError("max_distance must be < number of bands for exact recall")
        self.max_distance = max_distance
        self._buckets: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)

    def _bands(self, h: int):
        h = to_unsigned(h)
        for b in range(self.BANDS):
            yield b, (h >> (b * self.BAND_BITS)) & 0xFFFF

    def add(self, key: int, h: int) -> None:
        for band in self._bands(h):
            self._buckets[band].append((key, to_unsigned(h)))

    def find(self, h: int) -> int | None:
        """Key of an indexed near-duplicate, or None."""
        best: tuple[int, int] | None = None
        for band in self._bands(h):
            for key, other in self._buckets.get(band, ()):
                d = hamming(h, other)
                if d <= self.max_distance and (best is None or d < best[1]):
                    best = (key, d)
        return best[0] if best else None
