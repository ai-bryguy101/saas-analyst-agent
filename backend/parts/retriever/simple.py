"""Single-method retrievers. Hybrid search merged by rank (D4) arrives in
001 phase 2 as another part in this slot."""
from __future__ import annotations

from harness.registry import Part, register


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
