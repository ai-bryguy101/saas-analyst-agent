"""Checks on the parse store (spec 003).

code_check   IDs read from images, compared with IDs in structured records.
             Image text is kept as read. A mismatch is reported, not fixed.
fact_check   The 52-fact test: each golden fact's evidence strings must be
             found in the parsed blocks or rows of the named file.
count_check  Row and record counts for a few files, counted a second way
             straight from the raw bytes.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from harness.parse.store import ParseStore, q

# An ID: letters and digits, 6+ long, at least 3 digits and 1 letter.
ID_RE = re.compile(r"\b[A-Z0-9][A-Z0-9-]{4,}[A-Z0-9]\b")
# Characters that a reader can confuse: letter -> digit.
CONFUSABLE = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1",
                            "S": "5", "B": "8", "Z": "2", "G": "6"})


DATE_RE = re.compile(r"(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)-\d{1,2}-\d{2,4}")


def is_id(tok: str) -> bool:
    if DATE_RE.fullmatch(tok):                   # fax header dates such as MAR-06-2004
        return False
    d = sum(c.isdigit() for c in tok)
    return d >= 3 and any(c.isalpha() for c in tok)


def shape(tok: str) -> str:
    """The form two IDs share when they differ only in confusable characters."""
    return tok.translate(CONFUSABLE).replace("-", "")


def ids(text: str) -> list[str]:
    return [t for t in ID_RE.findall(text) if is_id(t)]


def _is_machine(tags: str | None) -> bool:
    return bool(tags) and "machine-read" in tags


def code_check(store: ParseStore, log=print) -> dict:
    """Compare IDs in image text with IDs in the other parsed files."""
    db = store.db
    found = []                                   # (path, locator, token)
    for path, loc, text in db.execute(
            "SELECT path, locator, text FROM blocks WHERE kind='image_text'"):
        for tok in dict.fromkeys(ids(text)):
            found.append((path, loc, tok))
    want = {shape(t) for _, _, t in found}
    where: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))   # shape -> token -> files

    def scan(path: str, text: str) -> None:
        for tok in ID_RE.findall(text):
            s = shape(tok)
            if s in want and is_id(tok):
                where[s][tok].add(path)

    for path, text, tags in db.execute("SELECT path, text, tags FROM blocks WHERE kind != 'image_text'"):
        if not _is_machine(tags):
            scan(path, text)
    for name, path in db.execute("SELECT table_name, path FROM tables_index").fetchall():
        for row in db.execute(f"SELECT * FROM {q(name)}"):
            scan(path, " ".join(v for v in row[2:] if v))

    db.execute("DELETE FROM code_checks")
    rows, counts = [], {"same": 0, "differs": 0, "not in records": 0}
    for path, loc, tok in found:
        others = {t: sorted(p for p in ps if p != path) for t, ps in where.get(shape(tok), {}).items()}
        others = {t: ps for t, ps in others.items() if ps}
        if tok in others:
            verdict, rec, files = "same", tok, others[tok]
        elif others:
            rec = max(others, key=lambda t: len(others[t]))
            files = others[rec]
            diff = ", ".join(f"{a} vs {b}" for a, b in zip(tok, rec) if a != b)
            verdict = f"differs ({diff})"
        else:
            verdict, rec, files = "not in records", "", []
        counts["differs" if verdict.startswith("differs") else verdict] += 1
        rows.append((path, loc, tok, rec, json.dumps(files[:5]), verdict))
    db.executemany("INSERT INTO code_checks VALUES (?,?,?,?,?,?)", rows)
    db.commit()
    flags = [{"file": p, "where": l, "image_says": t, "records_say": r, "records_in": json.loads(f),
              "verdict": v} for p, l, t, r, f, v in rows if v.startswith("differs")]
    log(f"code check: {len(rows)} IDs read from images; {counts['same']} same, "
        f"{counts['differs']} differ, {counts['not in records']} not in records")
    return {"ids": len(rows), **counts, "flags": flags}


# --- the 52-fact check ----------------------------------------------------
def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).casefold()
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip()


def fact_check(store: ParseStore, evidence: Path, log=print) -> dict:
    """Each fact passes when every evidence string of every entry is found."""
    import yaml
    facts = yaml.safe_load(evidence.read_text())["facts"]
    flagged = {r[0]: r[1] for r in store.db.execute(
        "SELECT path, group_concat(read_value || ' vs ' || records_value, '; ') FROM code_checks "
        "WHERE verdict LIKE 'differs%' GROUP BY path")}
    out, passed, cache = [], 0, {}
    for fid, entries in facts.items():
        ok_fact, rows = True, []
        for e in entries:
            path = e["file"]
            if path not in cache:
                cache[path] = norm("\n".join(store.texts(path)))
            hay = cache[path]
            for s in e["contains"]:
                n = norm(s)
                if n in hay:
                    status = "found"
                elif e.get("machine_read") and shape(n.upper()) in shape(hay.upper()):
                    status = "misread"        # found only with O/0-style swaps
                else:
                    status = "missing"
                if status != "found":
                    ok_fact = False
                rows.append({"file": path, "string": s, "status": status,
                             "machine_read": bool(e.get("machine_read")),
                             **({"code_check": flagged[path]} if status == "misread" and path in flagged else {})})
        passed += ok_fact
        out.append({"fact": fid, "passed": ok_fact, "strings": rows})
    strings = [r for f in out for r in f["strings"]]
    summary = {"facts": len(out), "facts_passed": passed,
               "strings": len(strings),
               "found": sum(r["status"] == "found" for r in strings),
               "misread": sum(r["status"] == "misread" for r in strings),
               "missing": sum(r["status"] == "missing" for r in strings),
               "misses": [{"fact": f["fact"], **r} for f in out for r in f["strings"] if r["status"] != "found"],
               "detail": out}
    log(f"fact check: {passed}/{len(out)} facts; strings found {summary['found']}/{len(strings)}, "
        f"misread {summary['misread']}, missing {summary['missing']}")
    return summary


# --- count checks -----------------------------------------------------------
def _csv_records(data: bytes, encoding: str = "utf-8-sig", delimiter: str = ",") -> int:
    """Records after the header row, counted by the csv module itself."""
    rows = list(csv.reader(io.StringIO(data.decode(encoding), newline=""), delimiter=delimiter))
    return sum(1 for r in rows[1:] if any(c.strip() for c in r))


def _json_list(data: bytes, key: str | None = None) -> int:
    obj = json.loads(data)
    if key:
        obj = obj[key]
    return len(obj)


def _jsonl(data: bytes) -> int:
    return sum(1 for ln in data.splitlines() if ln.strip())


COUNTS = [
    # (file, how to count it from the raw bytes)
    ("data/raw/crm_salesforce_export_2026-10/Task.csv", lambda b: _csv_records(b)),
    ("data/raw/crm_salesforce_export_2026-10/Account.csv", lambda b: _csv_records(b)),
    ("data/raw/support_helpdesk_2011-2019/tickets_export.json.gz", lambda b: _json_list(gzip.decompress(b))),
]


def _stored_rows(store: ParseStore, path: str) -> int:
    return sum(r[0] for r in store.db.execute("SELECT rows FROM tables_index WHERE path=?", (path,)))


def count_check(store: ParseStore, root: Path, log=print) -> dict:
    """Two kinds of count check.

    1. For a few named files: rows in the store == records counted a second
       way from the raw bytes (csv module, json.loads).
    2. For every file: rows in its t_* tables == the row count in files."""
    named = []
    for path, how in COUNTS:
        p = root / path
        if not p.exists():
            continue
        want = how(p.read_bytes())
        got = _stored_rows(store, path)
        if path.endswith(".json.gz"):          # tickets also kept as record blocks
            got = got or store.db.execute(
                "SELECT count(*) FROM blocks WHERE path=? AND kind='record'", (path,)).fetchone()[0]
        named.append({"file": path, "raw_count": want, "stored": got, "ok": want == got})
    bad = []
    for path, rows in store.db.execute("SELECT path, rows FROM files WHERE rows > 0").fetchall():
        real = sum(store.db.execute(f"SELECT count(*) FROM {q(t)}").fetchone()[0]
                   for (t,) in store.db.execute("SELECT table_name FROM tables_index WHERE path=?", (path,)))
        if real != rows:
            bad.append({"file": path, "files_table": rows, "in_tables": real})
    ok = all(n["ok"] for n in named) and not bad
    log(f"count check: {sum(n['ok'] for n in named)}/{len(named)} named files match; "
        f"{len(bad)} files where stored rows differ from the files table")
    return {"ok": ok, "named": named, "round_trip_bad": bad}
