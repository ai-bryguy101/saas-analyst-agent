"""In-memory store saved as JSON lines in the index folder. For stand-ins and
small corpora; Postgres + pgvector (D1) arrives in 001 phase 1."""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

from harness.registry import Part, register
from harness.types import Hit, Passage

WORD = re.compile(r"[a-z0-9]+")


@register("store", "memory")
class MemoryStore(Part):
    """Passages and vectors in memory, BM25-style keyword search, cosine
    vector search, no SQL."""
    supports_sql = False

    def __init__(self, settings=None):
        super().__init__(settings)
        self.dir: Path | None = None
        self.passages: list[Passage] = []
        self.vectors: list[list[float]] = []
        self._by_id: dict[str, int] = {}
        self._by_src: dict[str, list[int]] = defaultdict(list)
        self._tf: list[Counter] = []
        self._df: Counter = Counter()

    def open(self, index_dir):
        self.dir = Path(index_dir)
        f = self.dir / "passages.jsonl"
        if not (self.dir / "manifest.json").exists() or not f.exists():
            return False
        for line in f.read_text().splitlines():
            r = json.loads(line)
            self._add_one(Passage(**r["passage"]), r["vector"])
        return True

    def _add_one(self, p, v):
        i = len(self.passages)
        self.passages.append(p)
        self.vectors.append(v)
        self._by_id[p.id] = i
        self._by_src[p.source_file].append(i)
        tf = Counter(WORD.findall(p.text.lower()))
        self._tf.append(tf)
        self._df.update(tf.keys())

    def add(self, passages, vectors):
        for p, v in zip(passages, vectors):
            self._add_one(p, v)

    def finish(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with (self.dir / "passages.jsonl").open("w") as f:
            for p, v in zip(self.passages, self.vectors):
                f.write(json.dumps({"passage": p.__dict__, "vector": [round(x, 5) for x in v]}) + "\n")

    def count(self):
        return len(self.passages)

    def get(self, passage_id):
        i = self._by_id.get(passage_id)
        return self.passages[i] if i is not None else None

    def find_by_source(self, source_file):
        return [self.passages[i] for i in self._by_src.get(source_file, [])]

    def keyword_search(self, query, k, method=None):
        # one keyword method here; `method` is accepted so retrievers that name
        # one (bm25, builtin) still run on the memory store
        terms = WORD.findall(query.lower())
        n = len(self.passages) or 1
        avg = sum(sum(t.values()) for t in self._tf) / n if self._tf else 1
        scores = []
        for i, tf in enumerate(self._tf):
            dl = sum(tf.values()) or 1
            s = 0.0
            for t in terms:
                if tf[t]:
                    idf = math.log(1 + (n - self._df[t] + 0.5) / (self._df[t] + 0.5))
                    s += idf * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * dl / avg))
            if s > 0:
                scores.append((s, i))
        scores.sort(reverse=True)
        return [Hit(self.passages[i], s, "keyword") for s, i in scores[:k]]

    def vector_search(self, vector, k):
        scores = sorted(((sum(a * b for a, b in zip(vector, v)), i)
                         for i, v in enumerate(self.vectors)), reverse=True)
        return [Hit(self.passages[i], s, "vector") for s, i in scores[:k]]

    def describe_schema(self):
        return "This store has documents only, no tables."

    def run_sql(self, sql, timeout_s):
        raise NotImplementedError("the memory store has no SQL tables")
