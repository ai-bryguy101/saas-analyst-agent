"""Run log (US7, HR-010, HR-011): one database row for every question the
agent answers, written after every completed exam run and every `ask`.

Bryan's choices (Dec 1):
  L1 A  one SQLite file, results/agent_log.sqlite
  L2 C  the setup ID is a hash of the parts (s-3f9a2c1b) plus a short label
        (S001) in order of first use, and there is always a key from each
        hash back to its setup
  L3    each row holds the metrics and whether the answer was satisfactory;
        no question text, answer text or trace path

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
from harness.slots import SLOTS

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
  answer_id          TEXT PRIMARY KEY,          -- <run_id>/<fact_id> or ask/<time>
  setup_id           TEXT NOT NULL REFERENCES setups(setup_id),
  kind               TEXT NOT NULL CHECK (kind IN ('exam', 'ask')),
  run_id             TEXT,
  fact_id            TEXT,                      -- exam question id (GF01 ...); null for ask
  split              TEXT,                      -- tuning | heldout; null for ask
  answer_sha         TEXT,                      -- links Bryan's marks; not the answer text
  answered_at        TEXT NOT NULL,
  satisfactory       TEXT NOT NULL CHECK (satisfactory IN ('yes', 'no', 'pending')),
  satisfactory_by    TEXT NOT NULL,             -- code check | your mark | no citations | your thumb | waiting for your mark | not rated
  sources_ok         INTEGER,                   -- cites a file in the fact's trail; null for ask
  citations_kept     INTEGER NOT NULL,
  citations_dropped  INTEGER NOT NULL,
  steps              INTEGER NOT NULL,
  tool_calls         INTEGER NOT NULL,
  input_tokens       INTEGER NOT NULL,
  output_tokens      INTEGER NOT NULL,
  cache_read_tokens  INTEGER NOT NULL,
  cache_write_tokens INTEGER NOT NULL,
  cost_usd           REAL NOT NULL,
  seconds            REAL NOT NULL,
  stop_reason        TEXT NOT NULL,
  model_id           TEXT NOT NULL,
  index_fingerprint  TEXT NOT NULL,
  code_version       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS answers_by_setup ON answers(setup_id);
CREATE VIEW IF NOT EXISTS setup_summary AS
  SELECT s.label, s.setup_id, s.name, a.kind,
         count(*)                                      AS answers,
         sum(a.satisfactory = 'yes')                   AS satisfactory_yes,
         sum(a.satisfactory = 'no')                    AS satisfactory_no,
         sum(a.satisfactory = 'pending')               AS pending,
         round(100.0 * avg(a.sources_ok), 1)           AS sources_ok_pct,
         round(avg(a.cost_usd), 6)                     AS avg_cost_usd,
         round(avg(a.seconds), 3)                      AS avg_seconds,
         round(avg(a.steps), 2)                        AS avg_steps
  FROM answers a JOIN setups s USING (setup_id)
  GROUP BY s.setup_id, a.kind ORDER BY s.label, a.kind;
"""

ANSWER_COLS = ["answer_id", "setup_id", "kind", "run_id", "fact_id", "split", "answer_sha",
               "answered_at", "satisfactory", "satisfactory_by", "sources_ok",
               "citations_kept", "citations_dropped", "steps", "tool_calls",
               "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
               "cost_usd", "seconds", "stop_reason", "model_id", "index_fingerprint",
               "code_version"]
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
    con.executescript(SCHEMA)
    return con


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
        c = canon["parts"][slot]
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

def _usage_cols(u: dict) -> dict:
    return {"input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0),
            "cache_read_tokens": u.get("cache_read_tokens", 0),
            "cache_write_tokens": u.get("cache_write_tokens", 0)}


def _exam_satisfactory(row: dict, book: GradeBook) -> tuple[str, str]:
    from harness.results import verdict
    v, why = verdict(row, book)
    by = ("no citations" if why == "no citations" else
          "your mark" if why.startswith("your mark") else
          "waiting for your mark" if v == "pending" else "code check")
    return {"right": "yes", "wrong": "no", "pending": "pending"}[v], by


def _tool_calls(row: dict, run_dir: Path) -> int:
    if "tool_calls" in row:
        return row["tool_calls"]
    t = run_dir / "traces" / f"{row['fact_id']}.json"     # runs from before the count was kept
    if t.exists():
        return sum(1 for s in json.loads(t.read_text())["steps"] if s["kind"] == "tool")
    return 0


def setup_for_run(run_dir: Path) -> Setup:
    return parse_setup(yaml.safe_load((run_dir / "setup.yaml").read_text()), str(run_dir / "setup.yaml"))


def exam_rows(run_dir: Path, book: GradeBook, setup_id: str) -> list[dict]:
    from harness.results import load_rows
    meta = json.loads((run_dir / "meta.json").read_text())
    when = meta.get("finished") or meta.get("started") or _now()
    out = []
    for r in load_rows(run_dir):
        sat, by = _exam_satisfactory(r, book)
        out.append({
            "answer_id": f"{run_dir.name}/{r['fact_id']}", "setup_id": setup_id, "kind": "exam",
            "run_id": run_dir.name, "fact_id": r["fact_id"], "split": r["split"],
            "answer_sha": r["answer_sha"], "answered_at": r.get("at", when),
            "satisfactory": sat, "satisfactory_by": by,
            "sources_ok": int(bool(r["grade"]["sources_ok"])),
            "citations_kept": len(r["citations"]), "citations_dropped": len(r["dropped_citations"]),
            "steps": r["steps"], "tool_calls": _tool_calls(r, run_dir), **_usage_cols(r["usage"]),
            "cost_usd": r["cost_usd"], "seconds": r["seconds"], "stop_reason": r["stop_reason"],
            "model_id": r["model_id"] or "none",
            "index_fingerprint": meta.get("index", {}).get("fingerprint", meta.get("fingerprint", "")),
            "code_version": meta.get("code_version", "unknown"),
        })
    return out


def ask_row(r: dict) -> dict:
    """From one results/real-use.jsonl line."""
    rating = r.get("rating")
    return {
        "answer_id": r["answer_id"], "setup_id": r["setup_id"], "kind": "ask", "run_id": None,
        "fact_id": None, "split": None, "answer_sha": None, "answered_at": r["at"],
        "satisfactory": {"up": "yes", "down": "no"}.get(rating, "pending"),
        "satisfactory_by": "your thumb" if rating in ("up", "down") else "not rated",
        "sources_ok": None, "citations_kept": len(r["citations"]),
        "citations_dropped": len(r["dropped_citations"]), "steps": r["steps"],
        "tool_calls": r.get("tool_calls", 0), **_usage_cols(r["usage"]),
        "cost_usd": r["cost_usd"], "seconds": r["seconds"], "stop_reason": r.get("stop_reason", ""),
        "model_id": r["model_id"] or "none", "index_fingerprint": r["fingerprint"],
        "code_version": r.get("code_version", "unknown"),
    }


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


def log_ask(results: Path, real_use_row: dict) -> int:
    return _write(results, [ask_row(real_use_row)])


def apply_mark(results: Path, fact_id: str, sha: str, mark: str) -> int:
    """A mark Bryan adds later updates every row with those exact words,
    unless code already settled the row (no citations, or a failed value)."""
    if not db_path(results).exists():
        return 0
    with connect(results) as con:
        cur = con.execute(
            "UPDATE answers SET satisfactory = ?, satisfactory_by = 'your mark' "
            "WHERE kind = 'exam' AND fact_id = ? AND answer_sha = ? "
            "AND satisfactory_by IN ('waiting for your mark', 'your mark')",
            ("yes" if mark == "right" else "no", fact_id, sha))
        return cur.rowcount


def rebuild(results: Path, book: GradeBook) -> dict:
    """Recreate the database from the run folders, real-use log and key files.
    Labels come from the key files, so they never change on a rebuild."""
    from harness.results import run_dirs
    p = db_path(results)
    if p.exists():
        p.unlink()
    counts = {"exam_rows": 0, "ask_rows": 0, "ask_skipped": 0}
    for k in _read_key(results).values():
        with connect(results) as con:
            _upsert_setup(con, k, _slot_lines_from_canonical(k["canonical"]), k["first_used"])
    for d in run_dirs(results):
        counts["exam_rows"] += log_exam_run(results, d, book)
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
           f"{'yes':>5}{'no':>5}{'pend':>6}{'sources':>9}{'cost/q':>10}{'avg s':>8}"]
    for label, sid, name, kind, ans, y, no, pend, src, cost, secs, _ in rows:
        out.append(f"  {label:<6}{sid:<12}{name[:27]:<28}{kind:<6}{ans:>5}{y:>5}{no:>5}{pend:>6}"
                   f"{(str(src) + '%') if src is not None else '-':>9}{'$%.4f' % cost:>10}{secs:>8}")
    return "\n".join(out)


def key_text(results: Path) -> str:
    keys = sorted(_read_key(results).values(), key=lambda k: k["label"])
    if not keys:
        return "No setups have IDs yet. `harness check SETUP` gives one."
    out = []
    for k in keys:
        out.append(f"{k['label']}  {k['setup_id']}  {k['name']}  (first used {k['first_used']})")
        for slot, line in _slot_lines_from_canonical(k["canonical"]).items():
            out.append(f"      {slot:<10} {line}")
    return "\n".join(out)
