"""Stand-in answering models (US5). No calls, $0. They prove the frame and
the scorecard before any real model is plugged in."""
from __future__ import annotations

import re

from harness.exam.facts import load_facts, resolve_trail
from harness.paths import repo_root
from harness.registry import Part, register
from harness.types import Message, ModelReply, ToolCall, ToolSpec, Usage


@register("llm", "stand_in_empty")
class EmptyModel(Part):
    """Answers every question with "I don't know." Should score about 0."""
    model_id = "stand-in-empty"

    def complete(self, system, messages, tools, max_tokens) -> ModelReply:
        return ModelReply("I don't know.", [], Usage(), "end", self.model_id)


def _render(values, key="") -> list[str]:
    if isinstance(values, dict):
        return [x for k, v in values.items() for x in _render(v, k)]
    if isinstance(values, list):
        return [x for v in values for x in _render(v, key)]
    return [f"{key}: {values}" if key else str(values)]


@register("llm", "stand_in_perfect")
class PerfectModel(Part):
    """Reads the answer key. Opens each trail file, then answers with the key
    and cites what it opened. Should score 52 of 52 once written answers are
    marked; anything less means the frame or the scorecard is broken."""
    model_id = "stand-in-perfect"

    def __init__(self, settings=None):
        super().__init__(settings)
        root = repo_root()
        self.facts = {f.question: f for f in load_facts(root)}
        self.trails = {q: sorted({p for line in f.trail for p in resolve_trail(line, root)})
                       for q, f in self.facts.items()}

    def complete(self, system, messages: list[Message], tools: list[ToolSpec], max_tokens) -> ModelReply:
        question = messages[0].text.split("\n\nPassages:")[0].strip()
        fact = self.facts.get(question)
        if fact is None:
            return ModelReply("I don't know.", [], Usage(), "end", self.model_id)
        seen = [m for m in messages if m.role == "tool"]
        if not seen and any(t.name == "open_doc" for t in tools):
            calls = [ToolCall(f"c{i}", "open_doc", {"path": p})
                     for i, p in enumerate(self.trails[question])]
            if calls:
                return ModelReply("", calls, Usage(), "tool_use", self.model_id)
        # every passage id this conversation has seen
        text_seen = "\n".join([messages[0].text] + [r.content for m in seen for r in m.tool_results])
        ids = re.findall(r"^id: (\S+)$", text_seen, re.M)
        trail_ids = [i for i in ids if i.split("#")[0] in self.trails[question]]
        cites = " ".join(f"[cite:{i}]" for i in dict.fromkeys(trail_ids))
        body = fact.answer
        if fact.values not in (None, {}, []):
            body += "\n\nKey values: " + "; ".join(_render(fact.values))
        return ModelReply(f"{body} {cites}".strip(), [], Usage(), "end", self.model_id)
