"""Free, local, deterministic embedder: hashed bag of words. A baseline to
beat, not a real meaning model."""
from __future__ import annotations

import hashlib
import math
import re

from pydantic import BaseModel, ConfigDict

from harness.registry import Part, register

WORD = re.compile(r"[a-z0-9]+")


@register("embedder", "hashed_words")
class HashedWords(Part):
    """Hashes each word into one of `dims` buckets. $0, no meaning."""

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        dims: int = 256

    @property
    def name(self) -> str:
        return f"hashed_words-{self.s.dims}"

    @property
    def dims(self) -> int:
        return self.s.dims

    def _one(self, text: str) -> list[float]:
        v = [0.0] * self.s.dims
        for w in WORD.findall(text.lower()):
            h = int.from_bytes(hashlib.blake2b(w.encode(), digest_size=8).digest(), "big")
            v[h % self.s.dims] += 1.0 if (h >> 63) & 1 else -1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed(self, texts, kind="document"):
        return [self._one(t) for t in texts]
