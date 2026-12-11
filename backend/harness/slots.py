"""The 11 slot interfaces (HR-001; slot 11, the parser, ADR-0019). The frame calls parts only through these.

Each slot is a typing.Protocol: any class with these methods fits. Parts
register under a name with @register(slot, name) in harness.registry.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from harness.types import (
    Hit, LoopResult, Message, ModelReply, Passage, SourceDoc, ToolCall,
    ToolResult, ToolSpec,
)

if TYPE_CHECKING:
    from harness.context import LoopContext, ToolContext


@dataclass(frozen=True)
class SlotInfo:
    number: int
    title: str
    side: Literal["ingest", "query"]   # ingest-side swaps need a new index
    job: str


SLOTS: dict[str, SlotInfo] = {
    "llm": SlotInfo(1, "Answering model", "query",
                    "Reads the question, picks tools, writes the answer."),
    "embedder": SlotInfo(2, "Embedding model", "ingest",
                         "Turns passages and questions into vectors."),
    "tokenizer": SlotInfo(3, "Chunking tokenizer", "ingest",
                          "Counts tokens so the chunker knows where to cut."),
    "chunker": SlotInfo(4, "Chunker", "ingest",
                        "Cuts source files into citable passages."),
    "retriever": SlotInfo(5, "Retriever", "query",
                          "Finds candidate passages for a search."),
    "reranker": SlotInfo(6, "Reranker", "query",
                         "Reorders candidates so the best evidence is first."),
    "store": SlotInfo(7, "Data store", "ingest",
                      "Holds passages, vectors and analytics tables."),
    "tools": SlotInfo(8, "Tools", "query",
                      "What the agent may call. All read-only."),
    "prompts": SlotInfo(9, "Prompts", "query",
                        "System prompt and answer format, versioned."),
    "loop": SlotInfo(10, "Agent loop", "query",
                     "How steps chain: model, tools, model, until done."),
    "parser": SlotInfo(11, "Parser", "ingest",
                       "Reads raw files into labeled blocks and table rows."),
}
# A setup file may leave these slots out; they then hold this part, and a
# setup that keeps the default keeps the ID it had before the slot existed.
SLOT_DEFAULTS = {"parser": "raw_text"}
INGEST_SLOTS = [s for s, i in SLOTS.items() if i.side == "ingest"]


@runtime_checkable
class AnsweringModel(Protocol):
    """Slot 1. Our own interface (O1, Bryan: B). Adapters translate it to the
    native Claude API or to the OpenAI-compatible format (Ollama and others).
    `model_id` must have a row in harness/prices.yaml or paid runs refuse."""
    model_id: str

    def complete(self, system: str, messages: list[Message],
                 tools: list[ToolSpec], max_tokens: int) -> ModelReply: ...


@runtime_checkable
class Embedder(Protocol):
    """Slot 2. Same model for passages and questions; `kind` lets models that
    embed queries differently (Voyage input_type) do so."""
    name: str
    dims: int

    def embed(self, texts: list[str],
              kind: Literal["document", "query"]) -> list[list[float]]: ...


@runtime_checkable
class Tokenizer(Protocol):
    """Slot 3. The chunking tokenizer. Returns character spans of each token
    so a chunker can cut the original text without decoding. The answering
    model's own tokenizer is not this slot."""
    name: str

    def spans(self, text: str) -> list[tuple[int, int]]: ...

    def count(self, text: str) -> int: ...


@runtime_checkable
class Chunker(Protocol):
    """Slot 4. Every passage keeps its source file and a locator, because the
    locator is what a citation points at."""
    def chunk(self, doc: SourceDoc, tokenizer: Tokenizer) -> list[Passage]: ...


@runtime_checkable
class Store(Protocol):
    """Slot 7. One index per fingerprint (HR-003). `open` attaches to the
    index directory and says whether it is already built."""
    supports_sql: bool

    def open(self, index_dir: Path) -> bool: ...
    def add(self, passages: list[Passage], vectors: list[list[float]]) -> None: ...
    def finish(self) -> None: ...
    def count(self) -> int: ...
    def get(self, passage_id: str) -> Passage | None: ...
    def find_by_source(self, source_file: str) -> list[Passage]: ...
    def keyword_search(self, query: str, k: int) -> list[Hit]: ...
    def vector_search(self, vector: list[float], k: int) -> list[Hit]: ...
    def describe_schema(self) -> str: ...
    def run_sql(self, sql: str, timeout_s: float) -> list[dict]: ...


@runtime_checkable
class Retriever(Protocol):
    """Slot 5."""
    def retrieve(self, query: str, store: Store, embedder: Embedder,
                 k: int) -> list[Hit]: ...


@runtime_checkable
class Reranker(Protocol):
    """Slot 6. `none` passes hits through unchanged."""
    def rerank(self, query: str, hits: list[Hit], k: int) -> list[Hit]: ...


@runtime_checkable
class Tools(Protocol):
    """Slot 8. A set of read-only tools. SQL always goes through the SQL
    guard rail in ToolContext, whatever the tool set."""
    def specs(self, ctx: "ToolContext") -> list[ToolSpec]: ...
    def run(self, call: ToolCall, ctx: "ToolContext") -> ToolResult: ...


@runtime_checkable
class Prompts(Protocol):
    """Slot 9. A versioned prompt pack."""
    version: str

    def system(self, tool_names: list[str]) -> str: ...


@runtime_checkable
class AgentLoop(Protocol):
    """Slot 10. Owns the order of steps. Must call ctx.spend.check before and
    ctx.spend.record after every model call (the spend meter is a rail)."""
    def run(self, question: str, ctx: "LoopContext") -> LoopResult: ...


@runtime_checkable
class Parser(Protocol):
    """Slot 11. Reads one raw file for the chunker. `blocks` in the returned
    doc's meta carries the labeled blocks (kind, text, locator, fields, tags)
    when the part makes them; tables go to the parse store (spec 003)."""
    def read(self, root: Path, rel: str, max_bytes: int) -> SourceDoc: ...


PROTOCOLS = {
    "llm": AnsweringModel, "embedder": Embedder, "tokenizer": Tokenizer,
    "chunker": Chunker, "retriever": Retriever, "reranker": Reranker,
    "store": Store, "tools": Tools, "prompts": Prompts, "loop": AgentLoop,
    "parser": Parser,
}
