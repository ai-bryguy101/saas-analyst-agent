"""voyage-4 embedder (D5 / ADR-0006), through Voyage AI's HTTP API.

The key comes from VOYAGE_API_KEY in the environment or in a git-ignored
.env file at the repo root. It is never logged or written anywhere.

One request carries at most 1,000 texts and 320K tokens (Voyage's limits for
voyage-4). We send smaller batches (`batch_texts`, `batch_tokens`) so one
failed request costs little, and wait and retry on 429 (too many requests)
and 5xx answers. `cap_tokens` stops a run that would pass the budget before
it sends anything more.

Price (Voyage page, Dec 10): voyage-4 $0.06 per million tokens, the first
200M tokens per account free. Our corpus is about 75M tokens by estimate.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from harness.registry import Part, register

URL = "https://api.voyageai.com/v1/embeddings"


def api_key(env: str = "VOYAGE_API_KEY") -> str:
    k = os.environ.get(env)
    if k:
        return k.strip()
    here = Path(__file__).resolve()
    for d in here.parents:
        f = d / ".env"
        if f.is_file():
            for line in f.read_text().splitlines():
                if line.strip().startswith(env + "="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError(f"No {env}. Put {env}=... in the repo's .env file (git-ignored) or the environment.")


def urllib_post(url, body: dict, headers: dict, timeout: float) -> tuple[int, dict]:
    req = urllib.request.Request(url, json.dumps(body).encode(), headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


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

    @property
    def name(self) -> str:
        return f"{self.s.model}-{self.s.dims}"

    @property
    def dims(self) -> int:
        return self.s.dims

    @staticmethod
    def estimate(text: str) -> int:
        return int(len(text.split()) * 1.3) + 1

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
            data = self._call([texts[i] or " " for i in idx], kind)
            self.used_tokens += int((data.get("usage") or {}).get("total_tokens", est))
            for row in data["data"]:
                out[idx[row["index"]]] = row["embedding"]
        return out
