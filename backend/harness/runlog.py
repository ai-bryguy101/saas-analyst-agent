"""Run log (US7, HR-010, HR-011): one database row for every question the
agent answers, written after every completed exam run and every `ask`.

Bryan's choices (Dec 1):
  L1 A  one SQLite file, results/agent_log.sqlite
  L2 C  the setup ID is a hash of the parts (s-3f9a2c1b) plus a short label
        (S001) in order of first use, and there is always a key from each
        hash back to its setup
  L3    each row holds the metrics and whether the answer was satisfactory;
        Dec 2 he narrowed it: "I just want to keep if I say the answer is
        right and how much it cost in speed and spend". So a row is: right
        or not (satisfactory), cost_usd, seconds, plus the keys a row needs

The key has two copies that always agree: a file per setup in
results/setups/<setup_id>.yaml (the source of truth, so a label never moves)
and the `setups` table, mirrored to results/setup-key.csv for reading on
GitHub. Every answer row must name a setup in that table (foreign key)."""
from __future__ import annotations

import csv
import datetime as dt
import json
import sqlite3
from pathlib import Path

import yaml

from harness.exam.gradebook import GradeBook
from harness.setup import Setup, parse_setup
from harness.slots import SLOT_DEFAULTS, SLOTS

DB_NAME = "agent_log.sqlite"

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS setups (
  setup_id          TEXT PRIMARY KEY,           -- hash of parts, settings, corpus and run limits
  label             TEXT NOT NULL UNIQUE,       -- S001, S002 ... in order of first use
  name              TEXT NOT NULL,              -- name in the setup file when first used
  first_used        TEXT NOT NULL,
  last_used         TEXT NOT NULL,
  index_fingerprint TEXT NOT NULL,
  {", ".join(f'"{s}" TEXT NOT NULL' for s in SLOTS)},
  setup_json        TEXT NOT NULL               -- exactly what the hash was made from
);
CREATE TABLE IF NOT EXISTS answers (
  answer_id    TEXT PRIMARY KEY,                -- <run_id>/<fact_id> or ask/<time>
  setup_id     TEXT NOT NULL REFERENCES setups(setup_id),
  kind         TEXT NOT NULL CHECK (kind IN ('exam', 'sql', 'ask')),  -- sql = SQL exam (US8)
  fact_id      TEXT,                            -- exam question id (GF01 ..., SQ01 ...); null for ask
  answered_at  TEXT NOT NULL,
  answer_sha   TEXT,                            -- lets a later mark find this row; not the answer text
  satisfactory TEXT NOT NULL CHECK (satisfactory IN ('yes', 'no', 'pending')),
  cost_usd     REAL NOT NULL,
  seconds      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS answers_by_setup ON answers(setup_id);
CREATE VIEW IF NOT EXISTS setup_summary AS
  SELECT s.label, s.setup_id, s.name, a.kind,
         count(*)                            AS answers,
         sum(a.satisfactory = 'yes')         AS satisfactory_yes,
         sum(a.satisfactory = 'no')          AS satisfactory_no,
         sum(a.satisfactory = 'pending')     AS pending,
         round(avg(a.cost_usd), 6)           AS avg_cost_usd,
         round(sum(a.cost_usd), 6)           AS total_cost_usd,
         round(avg(a.seconds), 3)            AS avg_seconds
  FROM answers a JOIN setups s USING (setup_id)
  GROUP BY s.setup_id, a.kind ORDER BY s.label, a.kind;
"""

ANSWER_COLS = ["answer_id", "setup_id", "kind", "fact_id", "answered_at", "answer_sha",
               "satisfactory", "cost_usd", "seconds"]
KEY_COLS = ["label", "setup_id", "name", "first_used", "last_used", "index_fingerprint", *SLOTS]


class SetupKeyError(RuntimeError):
    """Two different setups gave the same hash, or a key file was edited."""


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def db_path(results: Path) -> Path:
    return results / DB_NAME


def connect(results: Path) -> sqlite3.Connection:
    results.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path(results))
    con.execute("PRAGMA foreign_keys = ON")
    _migrate(con)
    _add_slot_columns(con)
    con.executescript(SCHEMA)
    return con


def _add_slot_columns(con: sqlite3.Connection) -> None:
    """Logs made before a slot existed (the parser, ADR-0019) get its column,
    filled with the slot's default part."""
    have = {r[1] for r in con.execute("PRAGMA table_info(setups)")}
    if not have:
        return
    for slot in SLOTS:
        if slot not in have:
            con.execute(f'ALTER TABLE setups ADD COLUMN "{slot}" TEXT NOT NULL '
                        f"DEFAULT '{SLOT_DEFAULTS.get(slot, '?')}'")


def _migrate(con: sqlite3.Connection) -> None:
    """Logs made before the SQL exam only allow kind exam or ask. SQLite cannot
    change a CHECK, so copy the rows into a new answers table, once."""
    row = con.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'answers'").fetchone()
    if not row or "'sql'" in row[0]:
        return
    body = SCHEMA.split("CREATE TABLE IF NOT EXISTS answers", 1)[1].split("\n);", 1)[0] + "\n);"
    cols = ", ".join(ANSWER_COLS)
    con.executescript(f"""
      PRAGMA foreign_keys = OFF;
      BEGIN;
      DROP VIEW IF EXISTS setup_summary;
      ALTER TABLE answers RENAME TO answers_before_sql_exam;
      CREATE TABLE answers{body}
      INSERT INTO answers ({cols}) SELECT {cols} FROM answers_before_sql_exam;
      DROP TABLE answers_before_sql_exam;
      COMMIT;
      PRAGMA foreign_keys = ON;
    """)


# ---- the key: setup ID -> setup ---------------------------------------------

def _key_dir(results: Path) -> Path:
    return results / "setups"


def _read_key(results: Path) -> dict[str, dict]:
    d = _key_dir(results)
    out = {}
    if d.exists():
        for f in sorted(d.glob("s-*.yaml")):
            k = yaml.safe_load(f.read_text())
            out[k["setup_id"]] = k
    return out


def register(results: Path, setup: Setup, when: str | None = None) -> tuple[str, str]:
    """Give a setup its ID and label (once, forever) and record it in the key.
    Returns (setup_id, label)."""
    when = when or _now()
    sid, canon = setup.setup_id(), setup.canonical()
    keys = _read_key(results)
    if sid in keys:
        k = keys[sid]
        if k["canonical"] != json.loads(json.dumps(canon)):
            raise SetupKeyError(f"{sid} already names a different setup "
                                f"({_key_dir(results) / (sid + '.yaml')}); not logging")
    else:
        used = {k["label"] for k in keys.values()}
        n = len(keys) + 1
        while f"S{n:03d}" in used:
            n += 1
        k = {"setup_id": sid, "label": f"S{n:03d}", "name": setup.name, "first_used": when,
             "index_fingerprint": setup.fingerprint(), "canonical": canon}
        _key_dir(results).mkdir(parents=True, exist_ok=True)
        (_key_dir(results) / f"{sid}.yaml").write_text(
            "# Setup key: this hash ID and label always mean exactly these parts.\n"
            + yaml.safe_dump(k, sort_keys=False))
    with connect(results) as con:
        _upsert_setup(con, k, _slot_lines_from_canonical(k["canonical"]), when)
    write_key_csv(results)
    return sid, k["label"]


def _upsert_setup(con: sqlite3.Connection, k: dict, slot_lines: dict[str, str], when: str) -> None:
    row = con.execute("SELECT last_used FROM setups WHERE setup_id = ?", (k["setup_id"],)).fetchone()
    if row:
        con.execute("UPDATE setups SET last_used = max(last_used, ?) WHERE setup_id = ?",
                    (when, k["setup_id"]))
        return
    cols = ["setup_id", "label", "name", "first_used", "last_used", "index_fingerprint",
            *SLOTS, "setup_json"]
    vals = [k["setup_id"], k["label"], k["name"], k["first_used"], max(when, k["first_used"]),
            k["index_fingerprint"], *(slot_lines[s] for s in SLOTS),
            json.dumps(k["canonical"], sort_keys=True)]
    con.execute(f"INSERT INTO setups ({', '.join(chr(34) + c + chr(34) for c in cols)}) "
                f"VALUES ({', '.join('?' * len(cols))})", vals)


def _slot_lines_from_canonical(canon: dict) -> dict[str, str]:
    out = {}
    for slot in SLOTS:
        c = canon["parts"].get(slot) or {"part": SLOT_DEFAULTS.get(slot, "?"), "settings": {}}
        extra = ", ".join(f"{k}={v}" for k, v in sorted(c["settings"].items()))
        out[slot] = c["part"] + (f" ({extra})" if extra else "")
    return out


def write_key_csv(results: Path) -> None:
    with connect(results) as con:
        rows = con.execute(f"SELECT {', '.join(chr(34) + c + chr(34) for c in KEY_COLS)} "
                           "FROM setups ORDER BY label").fetchall()
    with (results / "setup-key.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(KEY_COLS)
        w.writerows(rows)


def label_of(results: Path, setup_id: str) -> str:
    k = _read_key(results).get(setup_id)
    return k["label"] if k else "?"


# ---- answer rows --------------------------------------------------------------

def _exam_satisfactory(row: dict, book: GradeBook) -> str:
    """Same verdict as the scorecard: the code check, or Bryan's mark."""
    from harness.results import verdict
    return {"right": "yes", "wrong": "no", "pending": "pending"}[verdict(row, book)[0]]


def setup_for_run(run_dir: Path) -> Setup:
    return parse_setup(yaml.safe_load((run_dir / "setup.yaml").read_text()), str(run_dir / "setup.yaml"))


def exam_rows(run_dir: Path, book: GradeBook, setup_id: str) -> list[dict]:
    from harness.results import load_rows
    meta = json.loads((run_dir / "meta.json").read_text())
    when = meta.get("finished") or meta.get("started") or _now()
    return [{"answer_id": f"{run_dir.name}/{r['fact_id']}", "setup_id": setup_id, "kind": "exam",
             "fact_id": r["fact_id"], "answered_at": r.get("at", when),
             "answer_sha": r["answer_sha"], "satisfactory": _exam_satisfactory(r, book),
             "cost_usd": r["cost_usd"], "seconds": r["seconds"]}
            for r in load_rows(run_dir)]


def ask_row(r: dict) -> dict:
    """From one results/real-use.jsonl line: his thumb decides."""
    return {"answer_id": r["answer_id"], "setup_id": r["setup_id"], "kind": "ask",
            "fact_id": None, "answered_at": r["at"], "answer_sha": None,
            "satisfactory": {"up": "yes", "down": "no"}.get(r.get("rating"), "pending"),
            "cost_usd": r["cost_usd"], "seconds": r["seconds"]}


def _write(results: Path, rows: list[dict]) -> int:
    if not rows:
        return 0
    with connect(results) as con:
        con.executemany(
            f"INSERT OR REPLACE INTO answers ({', '.join(ANSWER_COLS)}) "
            f"VALUES ({', '.join('?' * len(ANSWER_COLS))})",
            [[r[c] for c in ANSWER_COLS] for r in rows])
        last = max(r["answered_at"] for r in rows)
        con.execute("UPDATE setups SET last_used = max(last_used, ?) WHERE setup_id = ?",
                    (last, rows[0]["setup_id"]))
    write_key_csv(results)
    return len(rows)


def log_exam_run(results: Path, run_dir: Path, book: GradeBook) -> int:
    """Called after every exam run. Rewrites that run's rows, so --resume
    and repeat calls never duplicate a row."""
    setup = setup_for_run(run_dir)
    meta = json.loads((run_dir / "meta.json").read_text())
    sid, _ = register(results, setup, meta.get("started"))
    return _write(results, exam_rows(run_dir, book, sid))


def sql_rows(run_dir: Path, setup_id: str) -> list[dict]:
    """From one SQL exam run (results/sql_runs/<run>): the code decides right
    or wrong, so a row is never pending."""
    from harness.sqlexam.runner import load_rows
    return [{"answer_id": f"{run_dir.name}/{r['question_id']}", "setup_id": setup_id, "kind": "sql",
             "fact_id": r["question_id"], "answered_at": r["at"], "answer_sha": None,
             "satisfactory": "yes" if r["right"] else "no",
             "cost_usd": r["cost_usd"], "seconds": r["seconds"]}
            for r in load_rows(run_dir)]


def log_sql_run(results: Path, run_dir: Path) -> int:
    """Called after every SQL exam run. Rewrites that run's rows."""
    setup = setup_for_run(run_dir)
    meta = json.loads((run_dir / "meta.json").read_text())
    sid, _ = register(results, setup, meta.get("started"))
    return _write(results, sql_rows(run_dir, sid))


def log_ask(results: Path, real_use_row: dict) -> int:
    return _write(results, [ask_row(real_use_row)])


def apply_mark(results: Path, fact_id: str, sha: str, book: GradeBook) -> int:
    """A mark Bryan adds later updates every logged row with those exact
    words. The run's rows are recomputed with the scorecard's own verdict, so
    a row code already settled (no citations, a missing value) stays as it is."""
    from harness.results import run_dirs
    if not db_path(results).exists():
        return 0
    with connect(results) as con:
        ids = [r[0] for r in con.execute(
            "SELECT answer_id FROM answers WHERE kind = 'exam' AND fact_id = ? AND answer_sha = ?",
            (fact_id, sha))]
    runs = {i.rsplit("/", 1)[0] for i in ids}
    n = 0
    for d in run_dirs(results):
        if d.name in runs:
            log_exam_run(results, d, book)
            n += 1
    return n


def rebuild(results: Path, book: GradeBook) -> dict:
    """Recreate the database from the run folders, real-use log and key files.
    Labels come from the key files, so they never change on a rebuild."""
    from harness.results import run_dirs
    p = db_path(results)
    if p.exists():
        p.unlink()
    from harness.sqlexam.runner import run_dirs as sql_run_dirs
    counts = {"exam_rows": 0, "sql_rows": 0, "ask_rows": 0, "ask_skipped": 0}
    for k in _read_key(results).values():
        with connect(results) as con:
            _upsert_setup(con, k, _slot_lines_from_canonical(k["canonical"]), k["first_used"])
    for d in run_dirs(results):
        counts["exam_rows"] += log_exam_run(results, d, book)
    for d in sql_run_dirs(results):
        counts["sql_rows"] += log_sql_run(results, d)
    keys = _read_key(results)
    f = results / "real-use.jsonl"
    if f.exists():
        for line in f.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("setup_id") in keys and r.get("answer_id"):
                counts["ask_rows"] += log_ask(results, r)
            else:
                counts["ask_skipped"] += 1        # logged before setup IDs existed
    write_key_csv(results)
    return counts


def summary_text(results: Path) -> str:
    if not db_path(results).exists():
        return "No run log yet. It fills after the next `harness exam` or `harness ask`."
    with connect(results) as con:
        rows = con.execute("SELECT * FROM setup_summary").fetchall()
        n = con.execute("SELECT count(*) FROM answers").fetchone()[0]
    out = [f"Run log: {n} answer rows in {db_path(results).name}",
           f"  {'label':<6}{'setup id':<12}{'name':<28}{'kind':<6}{'rows':>5}"
           f"{'yes':>5}{'no':>5}{'pend':>6}{'cost/q':>10}{'total $':>10}{'avg s':>8}"]
    for label, sid, name, kind, ans, y, no, pend, cost, total, secs in rows:
        out.append(f"  {label:<6}{sid:<12}{name[:27]:<28}{kind:<6}{ans:>5}{y:>5}{no:>5}{pend:>6}"
                   f"{'$%.4f' % cost:>10}{'$%.4f' % total:>10}{secs:>8}")
    scores = latest_scores(results)
    if scores:
        out += ["", "Latest score per setup:",
                f"  {'label':<6}{'setup id':<12}{'name':<28}{'52-fact exam':<26}SQL exam"]
        for label, sid, name, exam, sql in scores:
            out.append(f"  {label:<6}{sid:<12}{name[:27]:<28}{exam:<26}{sql}")
    return "\n".join(out)


def latest_scores(results: Path) -> list[tuple]:
    """Each setup's newest exam run and newest SQL exam run, side by side.
    A run is the part of answer_id before the slash."""
    with connect(results) as con:
        rows = con.execute("""
          WITH runs AS (
            SELECT setup_id, kind, substr(answer_id, 1, instr(answer_id, '/') - 1) AS run,
                   max(answered_at) AS at, count(*) AS n,
                   sum(satisfactory = 'yes') AS yes, sum(satisfactory = 'pending') AS pend
            FROM answers WHERE kind IN ('exam', 'sql') GROUP BY setup_id, kind, run),
          newest AS (
            SELECT *, row_number() OVER (PARTITION BY setup_id, kind ORDER BY at DESC, run DESC) AS k
            FROM runs)
          SELECT s.label, s.setup_id, s.name, n.kind, n.n, n.yes, n.pend
          FROM newest n JOIN setups s USING (setup_id) WHERE n.k = 1 ORDER BY s.label""").fetchall()
    by = {}
    for label, sid, name, kind, n, yes, pend in rows:
        cell = f"{yes}/{n} right" + (f" +{pend} to mark" if pend else "")
        by.setdefault((label, sid, name), {"exam": "-", "sql": "-"})[kind] = cell
    return [(l, s, nm, v["exam"], v["sql"]) for (l, s, nm), v in by.items()]


def key_text(results: Path) -> str:
    keys = sorted(_read_key(results).values(), key=lambda k: k["label"])
    if not keys:
        return "No setups have IDs yet. `harness check SETUP` gives one."
    out = []
    for k in keys:
        out.append(f"{k['label']}  {k['setup_id']}  {k['name']}  (first used {k['first_used']})")
        for slot, line in _slot_lines_from_canonical(k["canonical"]).items():
            out.append(f"      {slot:<10} {line}")
        if "sql" in k["canonical"]:
            out.append(f"      {'sql':<10} " + ", ".join(f"{a}={b}" for a, b in k["canonical"]["sql"].items()))
    return "\n".join(out)
