"""Run the SQL exam for one setup (spec 002 US8, ADR-0016).

For each question: one model call with a fixed prompt (the schema text and
the question), take the one SELECT it writes, check it with the SQL guard,
run it on the exam tables as the read-only role, and compare the rows with
the frozen correct rows. Every step lands in results/sql_runs/<run>/:

  answers.jsonl   one row per question: the SQL, what it returned, right or not, why
  meta.json       setup, setup ID, model, prompt version, answer key version
  setup.yaml      the setup as it was

The setup's own prompts and loop slots are not used here: every setup gets
the same exam prompt, so the score compares models (and, later, SQL helper
parts), not prompt wording."""
from __future__ import annotations

import datetime as dt
import json
import platform
import re
import time
from pathlib import Path

import yaml

from harness.frame import Frame, code_version
from harness.rails.spend import BudgetExceeded
from harness.rails.sql_guard import SqlGuard, SqlRejected
from harness.sqlexam import tables
from harness.sqlexam.compare import compare
from harness.sqlexam.questions import MAX_ROWS, SqlQuestion, run_select, schema_for_model
from harness.types import Message, Usage

PROMPT_VERSION = "sql_exam_v2_plan_first"
# Plan first (ADR-0017): Llama 3.1 8B writes left to right and does not think
# before it answers, so the prompt makes it write its plan on the page first.
# Every SQL token can then lean on the plan. This is always on.
PLAN_STEPS = (
    "PLAN:\n"
    "Tables: the tables you will use\n"
    "Join: how they connect (which column equals which)\n"
    "One row: what one result row means\n"
    "Filters: the conditions, units and rounding\n"
)
SYSTEM = (
    "You write PostgreSQL 16 queries for a data analyst. First write a short plan in "
    "exactly this form:\n\n" + PLAN_STEPS + "\n"
    "Then write exactly one SELECT statement (WITH ... SELECT is fine) inside a ```sql "
    "block, built from that plan. Use only the tables and columns shown. Follow the "
    "question's units, rounding and answer shape exactly."
)
SHOW_ROWS = 20          # rows kept in answers.jsonl for people to read (ADR-0015: 20)


def user_message(schema: str, question: str, profiled: bool = False, real: bool = False) -> str:
    head = ("Tables (notes written by the automatic table profiler)" if profiled
            else "Tables (picked by the table finder, 1 sample row each)" if real
            else "Tables (with 2 sample rows each)")
    return f"{head}:\n\n{schema}\n\nQuestion: {question}"


def schema_source(frame: Frame, tables_version: str, log=print):
    """Return a function question -> schema text. Profiler off: the frozen
    schema text with 2 sample rows per table. Profiler on: the profiler's
    notes (ADR-0017), for every table or for the k closest to the question."""
    opts = frame.setup.sql
    if frame.open_analytics(log) is not None:
        # real tables: the finder's cards (or profiler notes) for each question
        a = frame.analytics
        return (lambda q: a.describe(q, tool=False)), (f"finder k={a.find_k}"
                                                       + (", profiler" if a.profiler else ""))
    if not opts.profiler:
        text = schema_for_model(frame.root)
        return (lambda q: text), None
    from harness import sql_profiler
    from harness.paths import index_root
    from harness.sqlexam.db import SCHEMA
    notes = sql_profiler.load_or_build(SCHEMA, tables_version, index_root(), log)
    emb = frame.parts["embedder"]
    return (lambda q: sql_profiler.notes_for(q, notes, emb, opts.profile_tables)), \
        sql_profiler.version_of(notes)


def extract_sql(text: str) -> str:
    """The SQL inside the first ```sql block, else the first ``` block, else
    the text from the first SELECT or WITH."""
    m = re.search(r"```sql\s*\n(.*?)```", text, re.S | re.I) or re.search(r"```\s*\n?(.*?)```", text, re.S)
    if m:
        sql = m.group(1)
    else:
        m = re.search(r"\b(with|select)\b.*", text, re.S | re.I)
        sql = m.group(0) if m else ""
    return sql.strip().rstrip(";").strip()


def extract_plan(text: str) -> str:
    """The plan: the text before the SQL block, from the word PLAN on."""
    head = re.split(r"```", text, maxsplit=1)[0]
    m = re.search(r"\bPLAN\b:?", head, re.I)
    return (head[m.start():] if m else head).strip()


_PLAN_WORDS = {"and", "the", "table", "tables", "with", "via", "plus", "from", "join", "joined",
               "only", "none", "cte", "ctes", "subquery", "for", "each", "all", "using", "alias"}


def check_plan(plan: str, sql: str, allowed: set[str]) -> list[str]:
    """Code checks on the plan (ADR-0017). It never blocks the query; the
    warnings are kept so a person, or a later retry helper, can use them."""
    from harness.rails.sql_guard import referenced_tables, _strip
    if not plan:
        return ["no plan written"]
    m = re.search(r"^\s*tables?\s*:(.*)$", plan, re.I | re.M)
    if not m:
        return ["the plan has no Tables line"]
    words = {w.lower() for w in re.findall(r"[a-z_][a-z0-9_]*", m.group(1), re.I)}
    named = {w for w in words if len(w) > 2 and w not in _PLAN_WORDS}
    out = [f"the plan names a table that does not exist: {t}" for t in sorted(named - allowed)]
    if sql:
        body = _strip(sql)
        ctes = {c.lower() for c in re.findall(r"(?:with|,)\s*([a-z_]\w*)\s+as\s*\(", body, re.I)}
        used = (referenced_tables(body) - ctes) & allowed
        extra = sorted(used - named)
        if extra:
            out.append(f"the SQL uses tables the plan did not name: {', '.join(extra)}")
    return out


def guard() -> SqlGuard:
    return SqlGuard(allowed_tables=set(tables.TABLES), max_rows=MAX_ROWS, timeout_s=5.0)


def new_run_dir(results: Path, setup_name: str) -> Path:
    stamp = dt.datetime.now().strftime("%Y-%m-%d-%H%M%S")
    slug = re.sub(r"[^a-z0-9-]+", "-", setup_name.lower()).strip("-")
    d = results / "sql_runs" / f"{stamp}-{slug}"
    d.mkdir(parents=True)
    return d


def run_query(sql: str, g: SqlGuard, select=None) -> dict:
    """Guard, run and time one query. The same shape the website shows next
    to an answer (spec 001 FR-SQL): sql, ok, columns, rows, row_count, error, ms.
    `select(sql, timeout_s)` runs it; the default is the exam tables' reader,
    the analytics tables pass their own (ADR-0023)."""
    q = {"sql": sql, "ok": False, "columns": [], "rows": [], "row_count": 0,
         "truncated": False, "error": None, "ms": 0}
    t0 = time.perf_counter()
    try:
        g.check(sql)
        cols, rows, cut = (select or run_select)(sql, g.timeout_s)
        q.update(ok=True, columns=cols, rows=rows, row_count=len(rows), truncated=cut)
    except SqlRejected as e:
        q["error"] = f"blocked by the SQL guard: {e}"
    except Exception as e:          # Postgres errors, timeouts: the model's SQL failed
        q["error"] = f"{type(e).__name__}: {str(e).strip().splitlines()[0][:300]}"
    q["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return q


def answer_one(frame: Frame, q: SqlQuestion, schema: str, expected: dict) -> dict:
    """One question. With sql.tables = analytics the guard, the reader and
    the plan check use the analytics tables (ADR-0023)."""
    a = frame.analytics
    g = SqlGuard(allowed_tables=set(a.allowed), max_rows=MAX_ROWS, timeout_s=5.0) if a else guard()
    allowed = set(a.allowed) if a else set(tables.TABLES)
    model = frame.parts["llm"]
    msgs = [Message("user", user_message(schema, q.question, frame.setup.sql.profiler, a is not None))]
    max_tokens = min(frame.setup.run.max_tokens, 800)
    t0 = time.perf_counter()
    frame.spend.check(model.model_id, (len(SYSTEM) + len(msgs[0].text)) // 4 + 1, max_tokens)
    reply = model.complete(SYSTEM, msgs, [], max_tokens)
    cost = frame.spend.record(model.model_id, reply.usage, "sql-exam")
    sql = extract_sql(reply.text)
    plan = extract_plan(reply.text)
    query = run_query(sql, g, a.run_select if a else None) if sql else {
        "sql": "", "ok": False, "columns": [], "rows": [], "row_count": 0, "truncated": False,
        "error": "the reply had no SQL", "ms": 0}
    query["plan"] = plan
    query["plan_warnings"] = check_plan(plan, sql, allowed)
    seconds = time.perf_counter() - t0
    want = expected["answers"][q.id]
    if not query["ok"]:
        right, why = False, query["error"]
    elif query["truncated"]:
        right, why = False, f"returned more than {MAX_ROWS} rows"
    else:
        v = compare(query["rows"], want["rows"], q.ordered, q.tolerance)
        right, why = v.right, v.why
    shown = dict(query, rows=query["rows"][:SHOW_ROWS])
    return {"question_id": q.id, "level": q.level, "traps": q.traps, "question": q.question,
            "reply": reply.text, "queries": [shown], "right": right, "why": why,
            "expected_rows": want["rows"][:SHOW_ROWS],
            "usage": reply.usage.__dict__, "cost_usd": round(cost, 6),
            "prompt_tokens_est": (len(SYSTEM) + len(msgs[0].text)) // 4,
            "seconds": round(seconds, 4), "model_id": reply.model_id,
            "at": dt.datetime.now().isoformat(timespec="seconds")}


def write_meta(run_dir: Path, frame: Frame, expected: dict, budget: float, n: int) -> None:
    meta = {"kind": expected.get("kind", "sql_exam"), "setup": frame.setup.name, "setup_id": frame.setup.setup_id(),
            "slots": frame.setup.slot_lines(), "sql_options": frame.setup.sql_line(),
            "model_ids": [frame.model_id],
            "prompt_version": PROMPT_VERSION, "tables_version": expected["tables_version"],
            "answer_key_frozen_at": expected["frozen_at"], "questions": n,
            "budget_usd": budget, "code_version": code_version(frame.root),
            "python": platform.python_version(),
            "started": dt.datetime.now().isoformat(timespec="seconds")}
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    (run_dir / "setup.yaml").write_text(yaml.safe_dump(frame.setup.model_dump(), sort_keys=False))


def run_sql_exam(frame: Frame, questions: list[SqlQuestion], expected: dict, run_dir: Path,
                 log=print) -> list[dict]:
    schema_for, profile_version = schema_source(frame, expected["tables_version"], log)
    if profile_version:
        meta = json.loads((run_dir / "meta.json").read_text())
        meta["profile_version"] = profile_version
        (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    rows = []
    with (run_dir / "answers.jsonl").open("a") as out:
        for i, q in enumerate(questions, 1):
            try:
                row = answer_one(frame, q, schema_for(q.question), expected)
            except BudgetExceeded:
                raise
            except Exception as e:      # a failure is a wrong answer, not a gap
                row = {"question_id": q.id, "level": q.level, "traps": q.traps,
                       "question": q.question, "reply": "", "queries": [], "right": False,
                       "why": f"failed: {type(e).__name__}: {e}", "expected_rows": [],
                       "usage": Usage().__dict__, "cost_usd": 0.0, "seconds": 0.0,
                       "model_id": frame.model_id,
                       "at": dt.datetime.now().isoformat(timespec="seconds")}
            out.write(json.dumps(row) + "\n")
            out.flush()
            rows.append(row)
            log(f"  [{i}/{len(questions)}] {q.id} {'right' if row['right'] else 'wrong'}"
                f"{'' if row['right'] else ': ' + row['why']}")
    meta = json.loads((run_dir / "meta.json").read_text())
    meta["finished"] = dt.datetime.now().isoformat(timespec="seconds")
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    return rows


def load_rows(run_dir: Path) -> list[dict]:
    f = run_dir / "answers.jsonl"
    return [json.loads(l) for l in f.read_text().splitlines() if l.strip()] if f.exists() else []


def run_dirs(results: Path) -> list[Path]:
    d = results / "sql_runs"
    return sorted(p for p in d.iterdir() if (p / "meta.json").exists()) if d.exists() else []


def scorecard_text(run_dir: Path) -> str:
    rows = load_rows(run_dir)
    meta = json.loads((run_dir / "meta.json").read_text())
    right = sum(r["right"] for r in rows)
    by_level = {}
    for r in rows:
        a, b = by_level.get(r["level"], (0, 0))
        by_level[r["level"]] = (a + r["right"], b + 1)
    cost = sum(r["cost_usd"] for r in rows)
    secs = sorted(r["seconds"] for r in rows)
    lines = [f"SQL exam {run_dir.name}",
             f"  Setup          {meta['setup']} ({meta['setup_id']}), model {', '.join(meta['model_ids'])}",
             f"  SQL helpers    {meta.get('sql_options', 'plan first')}",
             f"  Right          {right} of {len(rows)}",
             "  By level       " + ", ".join(f"{k} {a}/{b}" for k, (a, b) in sorted(by_level.items())),
             f"  Cost           ${cost:.4f} total, ${cost / max(len(rows), 1):.4f} per question",
             f"  Median time    {secs[len(secs) // 2] if secs else 0:.2f} s"]
    wrong = [r for r in rows if not r["right"]]
    if wrong:
        lines.append("  Wrong:")
        lines += [f"    {r['question_id']}  {r['why']}" for r in wrong]
    return "\n".join(lines)
