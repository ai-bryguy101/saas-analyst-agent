"""The 20 SQL exam questions and their frozen correct answers.

data/sql_exam/questions.yaml   the questions and the reference SQL (gold_sql)
data/sql_exam/expected.json    the correct rows, written by `harness sql-exam freeze`
data/sql_exam/schema.txt       the exact schema text the model sees, frozen with them

Freezing runs every gold_sql once and saves the rows. Grading compares with
those saved rows, never with a fresh run of gold_sql, so a later change to a
question or to the loader cannot quietly move the answer key. If the loaded
tables or a gold_sql no longer match what was frozen, grading stops and says
to freeze again."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from harness.sqlexam import db, tables
from harness.sqlexam.compare import DEFAULT_TOL, normalize

MAX_ROWS = 200          # SqlGuard.max_rows: the grader fetches at most this many + 1


class NotFrozen(RuntimeError):
    pass


@dataclass
class SqlQuestion:
    id: str
    level: str
    question: str
    gold_sql: str
    traps: list[str] = field(default_factory=list)
    ordered: bool = False
    tolerance: dict = field(default_factory=lambda: dict(DEFAULT_TOL))
    checks: str | None = None

    @property
    def gold_sha(self) -> str:
        return hashlib.sha256(" ".join(self.gold_sql.split()).encode()).hexdigest()[:12]


def exam_dir(root: Path) -> Path:
    return root / "data" / "sql_exam"


def load_questions(root: Path, only: list[str] | None = None) -> list[SqlQuestion]:
    raw = yaml.safe_load((exam_dir(root) / "questions.yaml").read_text())
    qs = [SqlQuestion(id=q["id"], level=q["level"], question=" ".join(q["question"].split()),
                      gold_sql=q["gold_sql"].strip(), traps=q.get("traps") or [],
                      ordered=bool(q.get("ordered", False)),
                      tolerance={**DEFAULT_TOL, **(q.get("tolerance") or {})},
                      checks=q.get("checks")) for q in raw]
    ids = [q.id for q in qs]
    if len(set(ids)) != len(ids):
        raise ValueError("questions.yaml has a repeated id")
    if only:
        want = {o.strip().upper() for o in only}
        qs = [q for q in qs if q.id in want]
    return qs


def run_select(sql: str, timeout_s: float = 5.0) -> tuple[list[str], list[list], bool]:
    """Run one SELECT as the read-only exam role. Returns (columns, rows,
    truncated). rows hold plain values (see compare.normalize)."""
    with db.reader(timeout_s) as con:
        cur = con.execute(sql)
        cols = [d.name for d in (cur.description or [])]
        got = cur.fetchmany(MAX_ROWS + 1)
    rows = [[normalize(v) for v in r] for r in got[:MAX_ROWS]]
    return cols, rows, len(got) > MAX_ROWS


def freeze(root: Path, log=print) -> Path:
    """Run every gold_sql and save the correct rows and the schema text."""
    loaded = tables.loaded_version()
    want = tables.tables_version(root)
    if loaded != want:
        raise NotFrozen(f"the exam tables are not loaded at version {want} "
                        f"(found {loaded}); run `harness sql-exam load` first")
    out = {"tables_version": want,
           "frozen_at": dt.datetime.now().isoformat(timespec="seconds"),
           "answers": {}}
    for q in load_questions(root):
        cols, rows, cut = run_select(q.gold_sql, timeout_s=30.0)
        if cut:
            raise ValueError(f"{q.id}: gold_sql returns more than {MAX_ROWS} rows")
        if not rows:
            raise ValueError(f"{q.id}: gold_sql returns no rows; an empty answer key proves nothing")
        out["answers"][q.id] = {"gold_sha": q.gold_sha, "columns": cols, "rows": rows}
        log(f"  {q.id}: {len(rows)} row(s) {rows[:3]}{' ...' if len(rows) > 3 else ''}")
    d = exam_dir(root)
    (d / "expected.json").write_text(json.dumps(out, indent=1) + "\n")
    (d / "schema.txt").write_text(tables.schema_text() + "\n")
    return d / "expected.json"


def load_expected(root: Path, questions: list[SqlQuestion], need_db: bool = True) -> dict:
    """The frozen answers, after checking they still fit the questions and,
    when need_db, the loaded tables."""
    p = exam_dir(root) / "expected.json"
    if not p.exists():
        raise NotFrozen("no data/sql_exam/expected.json yet; run `harness sql-exam freeze`")
    exp = json.loads(p.read_text())
    stale = [q.id for q in questions
             if q.id not in exp["answers"] or exp["answers"][q.id]["gold_sha"] != q.gold_sha]
    if stale:
        raise NotFrozen(f"gold_sql changed since the freeze for {', '.join(stale)}; "
                        "run `harness sql-exam freeze`")
    if exp["tables_version"] != tables.tables_version(root):
        raise NotFrozen("the table loader changed since the freeze; run `harness sql-exam load` "
                        "and `harness sql-exam freeze`")
    if need_db and tables.loaded_version() != exp["tables_version"]:
        raise NotFrozen(f"the database holds exam tables at version {tables.loaded_version()}, "
                        f"the answer key needs {exp['tables_version']}; run `harness sql-exam load`")
    return exp


def schema_for_model(root: Path) -> str:
    p = exam_dir(root) / "schema.txt"
    if not p.exists():
        raise NotFrozen("no data/sql_exam/schema.txt yet; run `harness sql-exam freeze`")
    return p.read_text().strip()
