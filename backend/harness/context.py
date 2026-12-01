"""What the frame hands to tools and loops. Rails live here so a swapped part
can use them but cannot replace them."""
from __future__ import annotations

from dataclasses import dataclass, field

from harness.rails.spend import SpendMeter
from harness.rails.sql_guard import SqlGuard
from harness.rails.trace import Trace
from harness.slots import (
    AnsweringModel, Embedder, Prompts, Reranker, Retriever, Store, Tools,
)


@dataclass
class ToolContext:
    store: Store
    embedder: Embedder
    retriever: Retriever
    reranker: Reranker
    sql_guard: SqlGuard
    trace: Trace
    search_k: int = 8
    fetched_ids: set[str] = field(default_factory=set)


@dataclass
class LoopContext:
    model: AnsweringModel
    tools: Tools
    prompts: Prompts
    tool_ctx: ToolContext
    spend: SpendMeter
    trace: Trace
    max_steps: int = 8
    max_tokens: int = 1500
