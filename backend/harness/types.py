"""Plain data shapes that move between slots. No behaviour lives here."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal


@dataclass
class SourceDoc:
    """One raw file as read from the corpus, before chunking."""
    path: str                      # repo-relative, e.g. data/raw/crm/Account.csv
    text: str
    meta: dict = field(default_factory=dict)


@dataclass
class Passage:
    """A chunk of a source file. Its id is what an answer cites."""
    id: str                        # "<path>#<locator>"
    source_file: str
    locator: str                   # e.g. "whole file", "tokens 0-499"
    text: str
    meta: dict = field(default_factory=dict)


@dataclass
class Hit:
    passage: Passage
    score: float
    why: str = ""                  # which search found it: keyword, vector, ...


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class ToolResult:
    call_id: str
    content: str
    passage_ids: list[str] = field(default_factory=list)
    is_error: bool = False


@dataclass
class Message:
    """One turn in our own message format (O1: adapters translate this)."""
    role: Literal["user", "assistant", "tool"]
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    # An adapter's own copy of an assistant turn, replayed unchanged on the
    # next call (the Claude API needs its thinking blocks back as sent).
    # Plain JSON data, keyed by adapter, e.g. {"anthropic": [...blocks]}.
    raw: dict | None = field(default=None, repr=False, compare=False)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_tokens + other.cache_read_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
        )


@dataclass
class ModelReply:
    text: str
    tool_calls: list[ToolCall]
    usage: Usage
    stop_reason: str               # end | tool_use | max_tokens | refusal
    model_id: str
    raw: dict | None = field(default=None, repr=False, compare=False)   # see Message.raw


@dataclass
class LoopResult:
    """What an agent loop hands back to the frame, before the rails."""
    text: str
    fetched_ids: set[str]
    usage: Usage
    steps: int
    model_id: str
    stop_reason: str


@dataclass
class Citation:
    n: int
    passage_id: str
    source_file: str
    locator: str


@dataclass
class Answer:
    question: str
    text: str                      # citation markers replaced by [1], [2], ...
    raw_text: str                  # what the model wrote
    citations: list[Citation]
    dropped_citations: list[str]   # cited but never fetched: removed by the rail
    usage: Usage
    cost_usd: float
    seconds: float
    model_id: str
    steps: int
    stop_reason: str
    tool_calls: int = 0
    # Every SQL query the agent ran for this answer, in order: sql, ok, columns,
    # rows (first 20), row_count, truncated, error, ms. The website shows these
    # beside the answer so a person can check the SQL by eye (spec 001 FR-014).
    queries: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)
