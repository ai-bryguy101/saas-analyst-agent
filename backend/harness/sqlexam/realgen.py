"""The real-table SQL exam (spec 004 US7, ADR-0023), written by code.

The first SQL exam (data/sql_exam) has 20 hand-written questions on 10
small tables. This one tests SQL on the real analytics tables, where the
hard part is finding the right table among 203 cards first.

Nobody writes these questions or answers by hand. Code picks tables and
columns from the database with a fixed seed, fills question templates, and
runs each reference query (gold_sql) once to freeze the correct rows. That
keeps the test fair in the way Bryan set on Dec 10: it is built by code from
the database, not tuned to our scenario.

Each question names the source FILE, never the Postgres table, so the model
must find the table with describe_schema (the table finder). gold_table is
kept for scoring the finder without a model (recall@k).

Kept out of prompts: no part of the harness reads data/sql_exam_real except
this module and the exam runner, and the runner shows the model only the
question text.

Templates (level):
  count_where   easy    rows where a column has one value
  count_distinct easy   how many different values a column has
  top_value     medium  the most common value of a column, with its count
  max_value     medium  the largest value of a typed number or time column
  per_month     hard    rows per calendar month of a timestamp column
  month_where   hard    rows in one month where a column has one value
"""
from __future__ import annotations

import datetime as dt
import json
import random
import re
from pathlib import Path

import yaml

from harness.analytics import TableCard
from harness.ingest.tables import q as qi
from harness.sqlexam.compare import DEFAULT_TOL, normalize
from harness.sqlexam.questions import MAX_ROWS, NotFrozen, SqlQuestion

GEN_VERSION = "r1"
SEED = 20261214
PER_TEMPLATE = {"count_where": 6, "count_distinct": 4, "top_value": 5, "max_value": 3,
                "per_month": 3, "month_where": 3}
LEVEL = {"count_where": "easy", "count_distinct": "easy", "top_value": "medium",
         "max_value": "medium", "per_month": "hard", "month_where": "hard"}
NUMERIC = {"integer", "bigint", "numeric"}


def exam_dir(root: Path) -> Path:
    return root / "data" / "sql_exam_real"


def describe_source(c: TableCard) -> str:
    """How a question names the data: by its file, as an analyst would."""
    if c.kind == "view" and len(c.files) == 1:
        return f"the file {c.files[0]}"
    if c.kind == "view" and len(c.files) == 2:
        return f"the 2 files {c.files[0]} and {c.files[1]}"
    if c.kind == "view":
        return (f"the {len(c.files)} files {_common_pattern(c.files)}, from {c.files[0]} "
                f"to {c.files[-1]}")
    src = f"the file {c.files[0]}"
    if c.source_table not in ("", "rows", "records"):
        src += f" (its part '{c.source_table}')"
    return src


def _common_pattern(files: list[str]) -> str:
    """data/raw/web_logs/x/access-2025-01.log.gz .. -12 -> data/raw/web_logs/x/access-*.log.gz"""
    if len(files) == 1:
        return files[0]
    a = re.split(r"(\d+)", files[0])
    out = []
    for i, part in enumerate(a):
        if i % 2 == 1 and any(re.split(r"(\d+)", f)[i:i + 1] != [part] for f in files[1:]):
            if not out or out[-1] != "*":
                out.append("*")
        else:
            out.append(part)
    return "".join(out).replace("*-*", "*").replace("**", "*")


def _usable(c: TableCard) -> bool:
    return c.rows >= 50 and c.columns and not c.name.startswith("t_email_archive")


def _col_stats(cur, table: str, col: str) -> tuple[int, list[tuple[str, int]]]:
    cur.execute(f"SELECT count(DISTINCT {qi(col)}) FROM {qi(table)}")
    distinct = cur.fetchone()[0]
    cur.execute(f"SELECT {qi(col)}::text, count(*) FROM {qi(table)} WHERE {qi(col)} IS NOT NULL "
                f"AND {qi(col)}::text <> '' GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 6")
    return distinct, cur.fetchall()


def _sq(v: str) -> str:
    return "'" + v.replace("'", "''") + "'"


def generate(con, schema: str, cards: list[TableCard], seed: int = SEED, log=print) -> list[dict]:
    """Questions as dicts (id, level, template, question, gold_sql, gold_table, ordered)."""
    rng = random.Random(seed)
    cur = con.cursor()
    cur.execute(f"SET search_path = {schema}")
    pool = [c for c in cards if _usable(c)]
    rng.shuffle(pool)
    want = dict(PER_TEMPLATE)
    used_tables: dict[str, int] = {}
    out: list[dict] = []

    def add(t: str, card: TableCard, question: str, sql: str, ordered: bool = False):
        out.append({"template": t, "level": LEVEL[t], "gold_table": card.name,
                    "question": question, "gold_sql": sql.strip(), "ordered": ordered})
        want[t] -= 1
        used_tables[card.name] = used_tables.get(card.name, 0) + 1

    for card in pool:
        if not any(v > 0 for v in want.values()):
            break
        if used_tables.get(card.name, 0) >= 2:
            continue
        src = describe_source(card)
        t = card.name
        cols = card.columns[:]
        rng.shuffle(cols)
        ts_cols = [c for c in cols if c[1] == "timestamp"]
        num_cols = [c for c in cols if c[1] in NUMERIC]
        templates = [k for k, v in want.items() if v > 0]
        rng.shuffle(templates)
        for tpl in templates:
            if used_tables.get(t, 0) >= 2:
                break
            if tpl == "per_month" and ts_cols:
                c = ts_cols[0]
                add(tpl, card, f"In {src}, how many rows fall in each calendar month of the "
                    f"{c[2]!r} column? Give the month as YYYY-MM and the row count, oldest month first.",
                    f"SELECT to_char(date_trunc('month', {qi(c[0])}), 'YYYY-MM') AS month, count(*) "
                    f"FROM {qi(t)} WHERE {qi(c[0])} IS NOT NULL GROUP BY 1 ORDER BY 1", ordered=True)
            elif tpl == "max_value" and (num_cols or ts_cols):
                c = (num_cols or ts_cols)[0]
                cur.execute(f"SELECT max({qi(c[0])}) FROM {qi(t)}")
                if cur.fetchone()[0] is None:
                    continue
                add(tpl, card, f"What is the largest value of the {c[2]!r} column in {src}? Return one value.",
                    f"SELECT max({qi(c[0])}) FROM {qi(t)}")
            elif tpl in ("count_where", "top_value", "count_distinct", "month_where"):
                for c in cols:
                    if c[1] in ("jsonb", "json"):
                        continue
                    distinct, top = _col_stats(cur, t, c[0])
                    if tpl == "count_distinct" and 30 <= distinct <= 50_000:
                        add(tpl, card, f"How many different values of the {c[2]!r} column are there "
                            f"in {src}? Count each value once; ignore empty values. Return one number.",
                            f"SELECT count(DISTINCT {qi(c[0])}) FROM {qi(t)} "
                            f"WHERE {qi(c[0])} IS NOT NULL AND {qi(c[0])}::text <> ''")
                        break
                    if tpl == "count_where" and 2 <= distinct <= 20 and len(top) >= 2:
                        v, n = top[min(1, len(top) - 1)] if rng.random() < 0.5 else top[0]
                        if n < 2:
                            continue
                        add(tpl, card, f"In {src}, how many rows have the {c[2]!r} column equal to "
                            f"{v!r}? Return one number.",
                            f"SELECT count(*) FROM {qi(t)} WHERE {qi(c[0])}::text = {_sq(v)}")
                        break
                    if tpl == "top_value" and 2 <= distinct <= 20 and len(top) >= 2 and top[0][1] > top[1][1]:
                        add(tpl, card, f"In {src}, which value of the {c[2]!r} column appears most "
                            f"often, and in how many rows? Ignore empty values. Return the value and the count.",
                            f"SELECT {qi(c[0])}, count(*) FROM {qi(t)} WHERE {qi(c[0])} IS NOT NULL "
                            f"AND {qi(c[0])}::text <> '' GROUP BY 1 ORDER BY 2 DESC LIMIT 1")
                        break
                    if tpl == "month_where" and ts_cols and 2 <= distinct <= 20 and c[1] != "timestamp":
                        ts = ts_cols[0]
                        cur.execute(f"SELECT to_char(date_trunc('month', {qi(ts[0])}), 'YYYY-MM'), count(*) "
                                    f"FROM {qi(t)} WHERE {qi(c[0])}::text = %s AND {qi(ts[0])} IS NOT NULL "
                                    "GROUP BY 1 ORDER BY 1", (top[-1][0],))
                        months = cur.fetchall()
                        if not months:
                            continue
                        m, _ = months[rng.randrange(len(months))]
                        v = top[-1][0]
                        add(tpl, card, f"In {src}, how many rows in {m} (by the {ts[2]!r} column) have the "
                            f"{c[2]!r} column equal to {v!r}? Return one number.",
                            f"SELECT count(*) FROM {qi(t)} WHERE {qi(c[0])}::text = {_sq(v)} "
                            f"AND {qi(ts[0])} >= DATE '{m}-01' "
                            f"AND {qi(ts[0])} < DATE '{m}-01' + INTERVAL '1 month'")
                        break
    for i, qd in enumerate(out, 1):
        qd["id"] = f"RQ{i:02d}"
    log(f"  generated {len(out)} questions from {len(used_tables)} tables (seed {seed})")
    return [{k: qd[k] for k in ("id", "level", "template", "gold_table", "question", "gold_sql", "ordered")}
            for qd in out]


def make(con, analytics, root: Path, log=print) -> Path:
    """Generate the questions and freeze their correct rows."""
    qs = generate(con, analytics.schema, analytics.cards, log=log)
    answers = {}
    for qd in qs:
        cols, rows, cut = analytics.run_select(qd["gold_sql"], 60.0, MAX_ROWS)
        if cut or not rows:
            raise ValueError(f"{qd['id']}: gold_sql gives {'too many' if cut else 'no'} rows")
        answers[qd["id"]] = {"gold_sha": SqlQuestion(qd["id"], "", "", qd["gold_sql"]).gold_sha,
                             "columns": cols, "rows": rows}
        log(f"  {qd['id']} {qd['template']}: {rows[:2]}{' ...' if len(rows) > 2 else ''}")
    d = exam_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    head = ("# Real-table SQL exam (spec 004 US7, ADR-0023). WRITTEN BY CODE:\n"
            "#   ./harness sql-exam make-real SETUP\n"
            "# Do not edit by hand, and never put these questions or answers in a\n"
            "# prompt, an example or a note: that would leak the test.\n")
    (d / "questions.yaml").write_text(head + yaml.safe_dump(qs, sort_keys=False, allow_unicode=True, width=100))
    exp = {"kind": "sql_exam_real", "generator": GEN_VERSION, "seed": SEED, "schema": analytics.schema,
           "tables_version": f"real-{analytics.sig}",
           "frozen_at": dt.datetime.now().isoformat(timespec="seconds"), "answers": answers}
    (d / "expected.json").write_text(json.dumps(exp, indent=1) + "\n")
    return d / "expected.json"


def load_questions(root: Path, only: list[str] | None = None) -> list[SqlQuestion]:
    p = exam_dir(root) / "questions.yaml"
    if not p.exists():
        raise NotFrozen("no data/sql_exam_real/questions.yaml yet; run `harness sql-exam make-real SETUP`")
    raw = yaml.safe_load(p.read_text())
    qs = [SqlQuestion(id=q["id"], level=q["level"], question=q["question"], gold_sql=q["gold_sql"],
                      traps=[q["template"]], ordered=bool(q.get("ordered")), tolerance=dict(DEFAULT_TOL))
          for q in raw]
    for q, r in zip(qs, raw):
        q.gold_table = r["gold_table"]          # for the finder check only
    if only:
        want = {o.strip().upper() for o in only}
        qs = [q for q in qs if q.id in want]
    return qs


def load_expected(root: Path, questions: list[SqlQuestion], sig: str | None) -> dict:
    p = exam_dir(root) / "expected.json"
    if not p.exists():
        raise NotFrozen("no data/sql_exam_real/expected.json yet; run `harness sql-exam make-real SETUP`")
    exp = json.loads(p.read_text())
    stale = [q.id for q in questions
             if q.id not in exp["answers"] or exp["answers"][q.id]["gold_sha"] != q.gold_sha]
    if stale:
        raise NotFrozen(f"gold_sql changed since the freeze for {', '.join(stale)}; run make-real again")
    if sig is not None and exp["tables_version"] != f"real-{sig}":
        raise NotFrozen("the analytics tables were loaded again since the real exam was made; "
                        "run `harness sql-exam make-real SETUP`")
    return exp


def check(analytics, questions: list[SqlQuestion], expected: dict, ks=(1, 3, 6, 10)) -> dict:
    """Model-free checks: every gold_sql passes the guard and gives the frozen
    rows as analyst_reader, and the finder's recall@k for the gold table."""
    from harness.rails.sql_guard import SqlGuard
    from harness.sqlexam.compare import compare
    g = SqlGuard(allowed_tables=analytics.allowed, max_rows=MAX_ROWS, timeout_s=30.0)
    rows, hits = [], {k: 0 for k in ks}
    for q in questions:
        g.check(q.gold_sql)
        cols, got, _ = analytics.run_select(q.gold_sql, 30.0, MAX_ROWS)
        same = compare(got, expected["answers"][q.id]["rows"], q.ordered, q.tolerance).right
        found = [c.name for c in analytics.finder.find(q.question, max(ks))]
        rank = found.index(q.gold_table) + 1 if q.gold_table in found else None
        for k in ks:
            hits[k] += bool(rank and rank <= k)
        rows.append({"id": q.id, "template": q.traps[0], "gold_table": q.gold_table,
                     "gold_rows_still_match": same, "finder_rank": rank})
    n = max(len(questions), 1)
    return {"questions": len(questions), "gold_sql_ok": sum(r["gold_rows_still_match"] for r in rows),
            "finder_recall": {f"@{k}": round(hits[k] / n, 3) for k in ks},
            "finder_hits": {f"@{k}": hits[k] for k in ks}, "rows": rows}
