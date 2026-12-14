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


def _plan_for(sql: str) -> str:
    """The stand-in's plan (ADR-0017 format), made from the gold SQL."""
    from harness.rails.sql_guard import _strip, referenced_tables
    body = _strip(sql)
    ctes = set(re.findall(r"(?:with|,)\s*([a-z_]\w*)\s+as\s*\(", body, re.I))
    tables = sorted(referenced_tables(body) - {c.lower() for c in ctes})
    return (f"PLAN:\nTables: {', '.join(tables)}\nJoin: as written in the SQL\n"
            "One row: the answer shape the question asks for\nFilters: as the question says")


@register("llm", "stand_in_perfect")
class PerfectModel(Part):
    """Reads the answer key. Opens each trail file, then answers with the key
    and cites what it opened. Should score 52 of 52 once written answers are
    marked, and 20 of 20 on the SQL exam (it answers with the gold SQL);
    anything less means the frame or the scorecard is broken."""
    model_id = "stand-in-perfect"

    def __init__(self, settings=None):
        super().__init__(settings)
        root = repo_root()
        self.facts = {f.question: f for f in load_facts(root)}
        self.trails = {q: sorted({p for line in f.trail for p in resolve_trail(line, root)})
                       for q, f in self.facts.items()}

    def _gold_sql(self, question: str) -> str | None:
        if not hasattr(self, "_sql"):
            from harness.sqlexam import realgen
            from harness.sqlexam.questions import NotFrozen, load_questions
            self._sql = {q.question: q.gold_sql for q in load_questions(repo_root())}
            try:                                    # the real-table exam too (ADR-0023)
                self._sql.update({q.question: q.gold_sql for q in realgen.load_questions(repo_root())})
            except NotFrozen:
                pass
        return self._sql.get(question.strip())

    def complete(self, system, messages: list[Message], tools: list[ToolSpec], max_tokens) -> ModelReply:
        first = messages[0].text
        if "\n\nQuestion: " in first:             # SQL exam (US8): answer with the gold SQL
            gold = self._gold_sql(first.rsplit("\n\nQuestion: ", 1)[1])
            if gold is not None:
                return ModelReply(f"{_plan_for(gold)}\n\n```sql\n{gold}\n```", [], Usage(),
                                  "end", self.model_id)
        gold = self._gold_sql(first)
        if gold is not None and any(t.name == "run_sql" for t in tools):
            seen = [m for m in messages if m.role == "tool"]
            if not seen:                            # asked an SQL exam question with run_sql: use it
                return ModelReply("", [ToolCall("q1", "run_sql", {"plan": _plan_for(gold), "sql": gold})], Usage(),
                                  "tool_use", self.model_id)
            return ModelReply("The query returned:\n" + seen[-1].tool_results[0].content, [],
                              Usage(), "end", self.model_id)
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
