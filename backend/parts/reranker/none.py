from harness.registry import Part, register


@register("reranker", "none")
class NoRerank(Part):
    """Keeps the retriever's order."""

    def rerank(self, query, hits, k):
        return hits[:k]
