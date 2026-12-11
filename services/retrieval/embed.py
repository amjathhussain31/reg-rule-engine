"""Local, deterministic text embedding (P4.4 decision): feature hashing of words and word bigrams.

Why not a neural model: no permitted host to download weights from in this environment, and determinism makes recall
measurements and tests reproducible. The interface is one method, so a local sentence-embedding model can replace it
later without touching callers (the column dimension is 256).
"""
from __future__ import annotations

import hashlib
import math
import re

DIM = 256
_WORD = re.compile(r"[a-z0-9₹]+(?:[.'][a-z0-9]+)*")
_STOP = frozenset("a an the of to in for on by and or is are be shall may any all with as at from that this these "
                  "which it its such under per".split())


def tokens(text: str) -> list[str]:
    words = [w for w in _WORD.findall(text.lower()) if w not in _STOP]
    return [_stem(w) for w in words]


def _stem(w: str) -> str:
    for suf in ("ations", "ation", "ings", "ing", "ies", "es", "s", "ed"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


class HashingEmbedder:
    dim = DIM

    def embed(self, text: str) -> list[float]:
        toks = tokens(text)
        feats = toks + [a + "_" + b for a, b in zip(toks, toks[1:], strict=False)]
        v = [0.0] * self.dim
        for f in feats:
            h = hashlib.sha256(f.encode()).digest()
            idx = int.from_bytes(h[:4], "big") % self.dim
            v[idx] += 1.0 if h[4] & 1 else -1.0
        norm = math.sqrt(sum(x * x for x in v))
        return [x / norm for x in v] if norm else v


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))
