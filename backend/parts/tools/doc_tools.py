"""Read-only document tools. describe_schema and run_sql (through the SQL
guard) are in sql_tools.py (`doc_sql_tools`), which adds them to these."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from harness.registry import Part, register
from harness.types import ToolResult, ToolSpec


def _fmt(p, limit: int) -> str:
    body = p.text if len(p.text) <= limit else p.text[:limit] + " [...]"
    return f"id: {p.id}\nsource: {p.source_file} ({p.locator})\n{body}"


@register("tools", "doc_tools")
class DocTools(Part):
    """search_docs and open_doc. Read-only."""

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        snippet_chars: int = 600
        open_chars: int = 4000
        open_max_passages: int = 6

    def specs(self, ctx):
        return [
            ToolSpec("search_docs", "Search the company documents. Returns passages with ids to cite.",
                     {"type": "object", "properties": {"query": {"type": "string"}},
                      "required": ["query"]}),
            ToolSpec("open_doc", "Open a source file by its path and return its passages.",
                     {"type": "object", "properties": {"path": {"type": "string"}},
                      "required": ["path"]}),
        ]

    def run(self, call, ctx):
        if call.name == "search_docs":
            q = str(call.args.get("query", ""))
            hits = ctx.retriever.retrieve(q, ctx.store, ctx.embedder, ctx.search_k * 3)
            hits = ctx.reranker.rerank(q, hits, ctx.search_k)
            ids = [h.passage.id for h in hits]
            ctx.trace.add("tool", "tools", name="search_docs", query=q, hits=ids)
            body = "\n\n".join(_fmt(h.passage, self.s.snippet_chars) for h in hits) or "No passages found."
            return ToolResult(call.id, body, ids)
        if call.name == "open_doc":
            path = str(call.args.get("path", ""))
            ps = ctx.store.find_by_source(path)[: self.s.open_max_passages]
            ids = [p.id for p in ps]
            ctx.trace.add("tool", "tools", name="open_doc", path=path, passages=ids)
            body = "\n\n".join(_fmt(p, self.s.open_chars) for p in ps) or f"No file indexed at {path}."
            return ToolResult(call.id, body, ids, is_error=not ps)
        return ToolResult(call.id, f"Unknown tool {call.name}.", [], True)
