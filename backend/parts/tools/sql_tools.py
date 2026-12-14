"""Document tools plus SQL tools (spec 002 US8, ADR-0016).

describe_schema returns the tables, columns and 2 sample rows each. run_sql
runs one read-only SELECT through the SQL guard rail and the read-only
database role, with a 5 s timeout, and shows the model at most 20 rows
(ADR-0015). Every query, right or failed, is kept on the answer
(Answer.queries), so the person can see the exact SQL beside the answer.

The setup's sql.tables picks the tables (ADR-0023): "exam" = the SQL exam's
10 tables (schema sqlexam); "analytics" = every table step 2 loaded. With
analytics, describe_schema takes a topic and shows the k tables the table
finder picks for it, and run_sql runs as the read-only role analyst_reader."""
from __future__ import annotations

from pydantic import ConfigDict

from harness.registry import register
from harness.types import ToolResult, ToolSpec
from parts.tools.doc_tools import DocTools


def _table(q: dict, limit: int) -> str:
    if not q["ok"]:
        return f"Query failed: {q['error']}"
    lines = [" | ".join(q["columns"])]
    lines += [" | ".join("NULL" if v is None else str(v) for v in r) for r in q["rows"][:limit]]
    more = q["row_count"] - limit
    if more > 0 or q["truncated"]:
        lines.append(f"... {more if more > 0 else 'more'} more row(s) not shown")
    return f"{q['row_count']}{'+' if q['truncated'] else ''} row(s)\n" + "\n".join(lines)


@register("tools", "doc_sql_tools")
class DocSqlTools(DocTools):
    """search_docs, open_doc, describe_schema and run_sql. Read-only."""

    class Settings(DocTools.Settings):
        model_config = ConfigDict(extra="forbid")
        sql_rows_shown: int = 20

    def specs(self, ctx):
        return super().specs(ctx) + [
            ToolSpec("describe_schema", "Show database tables that fit a topic: their columns, "
                     "types and sample rows. Call it before run_sql.",
                     {"type": "object", "properties": {
                         "topic": {"type": "string",
                                   "description": "What the tables should hold, e.g. 'invoices and "
                                                  "refunds' (empty = the question)"}}}),
            ToolSpec("run_sql", "Run one read-only PostgreSQL SELECT on those tables. Returns at "
                     f"most {self.s.sql_rows_shown} rows. Use it for counts, sums and other math. "
                     "Write the plan first: Tables, Join (which column equals which), One row "
                     "(what one result row means), Filters.",
                     {"type": "object", "properties": {
                         "plan": {"type": "string", "description": "Tables, Join, One row, Filters"},
                         "sql": {"type": "string"}},
                      "required": ["plan", "sql"]}),
        ]

    def run(self, call, ctx):
        if call.name == "describe_schema" and ctx.analytics is not None:
            topic = str(call.args.get("topic") or "").strip() or ctx.trace.question
            text = ctx.analytics.describe(topic)
            ctx.trace.add("tool", "tools", name="describe_schema", topic=topic)
            return ToolResult(call.id, text, [])
        if call.name == "describe_schema":
            from harness.paths import index_root, repo_root
            from harness.sqlexam import db, questions, tables
            if ctx.sql_profiler:            # the profiler's notes (ADR-0017)
                from harness import sql_profiler
                notes = sql_profiler.load_or_build(db.SCHEMA, tables.loaded_version() or "unknown",
                                                   index_root(), log=lambda *_: None)
                text = sql_profiler.notes_for(ctx.trace.question, notes, ctx.embedder,
                                              ctx.sql_profile_tables)
            else:
                try:
                    text = questions.schema_for_model(repo_root())
                except questions.NotFrozen:
                    text = tables.schema_text()
            ctx.trace.add("tool", "tools", name="describe_schema")
            return ToolResult(call.id, text, [])
        if call.name == "run_sql":
            from harness.sqlexam.runner import check_plan, run_query
            sql = str(call.args.get("sql", "")).strip().rstrip(";")
            plan = str(call.args.get("plan", "")).strip()
            q = run_query(sql, ctx.sql_guard,
                          ctx.analytics.run_select if ctx.analytics is not None else None)
            q["plan"] = plan
            q["plan_warnings"] = check_plan(plan if plan.lower().startswith("plan") else "PLAN:\n" + plan,
                                            sql, ctx.sql_guard.allowed_tables)
            ctx.queries.append(dict(q, rows=q["rows"][: self.s.sql_rows_shown]))
            ctx.trace.add("tool", "tools", name="run_sql", sql=sql, ok=q["ok"],
                          rows=q["row_count"], error=q["error"], ms=q["ms"])
            return ToolResult(call.id, _table(q, self.s.sql_rows_shown), [], is_error=not q["ok"])
        return super().run(call, ctx)
