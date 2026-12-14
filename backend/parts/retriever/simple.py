"""Retrievers: one search method each, plus hybrid (keyword + vector merged
by rank, D4). Spec 004 adds bm25, fulltext and hybrid."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from harness.registry import Part, register
from harness.types import Hit


@register("retriever", "keyword")
class Keyword(Part):
    """Keyword search only. Good for IDs and codes, misses paraphrase."""

    def retrieve(self, query, store, embedder, k):
        return store.keyword_search(query, k)


@register("retriever", "vector")
class Vector(Part):
    """Vector search only. Catches paraphrase, misses exact IDs."""

    def retrieve(self, query, store, embedder, k):
        return store.vector_search(embedder.embed([query], "query")[0], k)


def _keyword(store, query, k, method):
    try:
        return store.keyword_search(query, k, method=method)
    except TypeError:                     # a store with one keyword method
        return store.keyword_search(query, k)


@register("retriever", "bm25")
class BM25(Part):
    """Keyword search ranked by BM25 (pg_search on Postgres, ADR-0021)."""

    def retrieve(self, query, store, embedder, k):
        return _keyword(store, query, k, "bm25")


@register("retriever", "fulltext")
class FullText(Part):
    """Keyword search with Postgres built-in full text (tsvector + GIN +
    ts_rank_cd). The free option kept for the exam to compare (ADR-0021)."""

    def retrieve(self, query, store, embedder, k):
        return _keyword(store, query, k, "builtin")


class HybridSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keyword: Literal["bm25", "builtin"] = "bm25"   # which keyword search to merge
    rrf_k: int = Field(60, gt=0)                    # reciprocal rank fusion constant
    depth: int = Field(3, ge=1)                     # each search returns k * depth before the merge


@register("retriever", "hybrid")
class Hybrid(Part):
    """Keyword and vector search merged by rank (D4): reciprocal rank fusion.
    A passage scores 1/(rrf_k + rank) in each list it appears in; the sums
    are sorted. Ranks only, so the two scores never need the same scale."""
    Settings = HybridSettings

    def retrieve(self, query, store, embedder, k):
        n = k * self.s.depth
        kw = _keyword(store, query, n, self.s.keyword)
        vec = store.vector_search(embedder.embed([query], "query")[0], n)
        return rrf([kw, vec], k, self.s.rrf_k)


def rrf(lists, k, rrf_k=60):
    score, keep, why = {}, {}, {}
    for hits in lists:
        for rank, h in enumerate(hits, 1):
            pid = h.passage.id
            score[pid] = score.get(pid, 0.0) + 1.0 / (rrf_k + rank)
            keep.setdefault(pid, h.passage)
            why.setdefault(pid, []).append(f"{h.why}#{rank}")
    best = sorted(score, key=lambda p: (-score[p], p))[:k]
    return [Hit(keep[p], score[p], "hybrid(" + ",".join(why[p]) + ")") for p in best]
