"""voyage-4 embedder (D5 / ADR-0006), through Voyage AI's HTTP API.

The key comes from VOYAGE_API_KEY in the environment or in a git-ignored
.env file at the repo root. It is never logged or written anywhere.

One request carries at most 1,000 texts and 320K tokens (Voyage's limits for
voyage-4). We send smaller batches (`batch_texts`, `batch_tokens`) so one
failed request costs little, and wait and retry on 429 (too many requests)
and 5xx answers. `cap_tokens` stops a run that would pass the budget before
it sends anything more.

Price (Voyage page, checked Dec 17): voyage-4 $0.06 per million tokens, the
first 200M tokens per account free. Our corpus is about 75M tokens by estimate.

Money (ADR-0025): every batch goes through the spend meter. Before a batch is
sent, the meter checks its worst case against the monthly cap; a budget stop
raises BudgetExceeded and is never retried. After the batch, the meter writes
one ledger line at list price (the free tier is not subtracted, so the cap
counts high, never low). With no meter given, the part uses the real ledger.
"""
from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from harness import net
from harness.rails.spend import ledger_meter
from harness.registry import Part, register
from harness.types import Usage

URL = "https://api.voyageai.com/v1/embeddings"


def api_key(env: str = "VOYAGE_API_KEY") -> str:
    return net.api_key(env)


urllib_post = net.post_json


class TokenCap(RuntimeError):
    pass


@register("embedder", "voyage")
class Voyage(Part):
    """Voyage AI embeddings. A real meaning model; costs tokens."""

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        model: str = "voyage-4"
        dims: Literal[256, 512, 1024, 2048] = 1024      # voyage-4 output_dimension
        batch_texts: int = Field(128, gt=0, le=1000)
        batch_tokens: int = Field(100_000, gt=0, le=320_000)   # estimate: words x 1.3
        cap_tokens: int = Field(150_000_000, gt=0)       # stop before passing this many tokens in one run
        timeout_s: float = 60.0

    post = staticmethod(urllib_post)       # tests swap this for a fake

    def __init__(self, settings=None):
        super().__init__(settings)
        self.used_tokens = 0
        self._key = None
        self.spend = None                  # a SpendMeter; the frame or the CLI sets it

    @property
    def name(self) -> str:
        return f"{self.s.model}-{self.s.dims}"

    @property
    def dims(self) -> int:
        return self.s.dims

    @staticmethod
    def estimate(text: str) -> int:
        return int(len(text.split()) * 1.3) + 1

    @staticmethod
    def worst_tokens(text: str) -> int:
        """Upper bound for the money check: never below the word estimate, and
        at least one token per two characters."""
        return max(Voyage.estimate(text), len(text) // 2 + 1)

    def meter(self):
        if self.spend is None:
            self.spend = ledger_meter()
        return self.spend

    def batches(self, texts):
        cur, n = [], 0
        for i, t in enumerate(texts):
            e = self.estimate(t)
            if cur and (len(cur) >= self.s.batch_texts or n + e > self.s.batch_tokens):
                yield cur
                cur, n = [], 0
            cur.append(i)
            n += e
        if cur:
            yield cur

    def _call(self, items, kind):
        if self._key is None:
            self._key = api_key()
        body = {"input": items, "model": self.s.model, "input_type": kind,
                "output_dimension": self.s.dims, "truncation": True}
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        wait = 2.0
        for attempt in range(8):
            status, data = self.post(URL, body, headers, self.s.timeout_s)
            if status == 200:
                return data
            if status == 429 or status >= 500:
                time.sleep(wait)
                wait = min(wait * 2, 60)
                continue
            raise RuntimeError(f"Voyage answered {status}: {data.get('detail') or data}")
        raise RuntimeError("Voyage kept answering 429/5xx; try again later")

    def embed(self, texts, kind="document"):
        kind = "query" if kind == "query" else "document"
        out: list[list[float] | None] = [None] * len(texts)
        for idx in self.batches(texts):
            est = sum(self.estimate(texts[i]) for i in idx)
            if self.used_tokens + est > self.s.cap_tokens:
                raise TokenCap(f"stopping: {self.used_tokens:,} tokens used, the next batch would pass "
                               f"cap_tokens {self.s.cap_tokens:,}")
            meter = self.meter()
            # Before the call: a budget stop raises here and nothing is sent.
            meter.check(self.s.model, sum(self.worst_tokens(texts[i]) for i in idx), 0, kind="embed")
            data = self._call([texts[i] or " " for i in idx], kind)
            used = int((data.get("usage") or {}).get("total_tokens", est))
            self.used_tokens += used
            meter.record(self.s.model, Usage(used, 0), f"embed/{kind}", kind="embed")
            for row in data["data"]:
                out[idx[row["index"]]] = row["embedding"]
        return out
