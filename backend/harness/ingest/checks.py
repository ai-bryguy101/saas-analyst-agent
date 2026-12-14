"""Checks after ingest (spec 004).

1. Coverage (in build.py): every parsed block with text is in at least one
   passage, and every parsed table row is in Postgres.
2. Evidence: each of the 153 evidence strings of the 52-fact exam
   (data/exam/parse_evidence.yaml) is still findable after chunking:
     in_passage   inside one passage of the named file (best: one hit can show it)
     in_table     inside one SQL row of the named file (reachable by SQL, not text search)
     split        only across two passages (a chunk edge cut it)
     misread      found only with O/0-style swaps (the vision reader's error, as in step 1)
     missing      not found
3. Search probe: for each in_passage string, does keyword search put a
   passage holding it in the top 10? Run for BM25 and for built-in, so the
   two keyword options get a first, rough comparison. This is a smoke test,
   not the exam: the exam asks questions, not exact strings.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from harness.parse.checks import norm, shape
from harness.parse.store import q


def _table_rows(pdb: sqlite3.Connection, path: str) -> list[str]:
    out = []
    for name, cols in pdb.execute("SELECT table_name, columns FROM tables_index WHERE path=?", (path,)):
        cols = json.loads(cols)
        for row in pdb.execute(f"SELECT * FROM {q(name)}"):
            out.append(norm("; ".join(f"{c}: {v}" for c, v in zip(cols, row[2:]) if v not in (None, ""))))
    return out


def evidence(store, pdb: sqlite3.Connection, root: Path, log=print) -> dict:
    import yaml
    facts = yaml.safe_load((root / "data/exam/parse_evidence.yaml").read_text())["facts"]
    rows, cache = [], {}
    for fid, entries in facts.items():
        for e in entries:
            path = e["file"]
            if path not in cache:
                ps = store.find_by_source(path)
                cache[path] = ([norm(p.text) for p in ps], [p.id for p in ps], None)
            texts, ids, trows = cache[path]
            for s in e["contains"]:
                n = norm(s)
                where = [ids[i] for i, t in enumerate(texts) if n in t]
                if where:
                    status = "in_passage"
                else:
                    if trows is None:
                        trows = _table_rows(pdb, path)
                        cache[path] = (texts, ids, trows)
                    if any(n in r for r in trows):
                        status = "in_table"
                    elif n in " ".join(texts) or n in "\n".join(texts):
                        status = "split"
                    elif e.get("machine_read") and shape(n.upper()) in shape(" ".join(texts).upper()):
                        status = "misread"
                    else:
                        status = "missing"
                rows.append({"fact": fid, "file": path, "string": s, "status": status,
                             "passages": where[:3], "machine_read": bool(e.get("machine_read"))})
    by_fact = {}
    for r in rows:
        by_fact.setdefault(r["fact"], []).append(r["status"])
    ok = {f for f, st in by_fact.items() if all(s in ("in_passage", "in_table") for s in st)}
    counts = {k: sum(r["status"] == k for r in rows) for k in ("in_passage", "in_table", "split", "misread", "missing")}
    log(f"evidence: {len(ok)}/{len(by_fact)} facts fully findable; strings {counts}")
    return {"facts": len(by_fact), "facts_findable": len(ok), "strings": len(rows), **counts,
            "not_findable": [r for r in rows if r["status"] not in ("in_passage", "in_table")],
            "detail": rows}


def search_probe(store, detail: list[dict], k: int = 10, log=print) -> dict:
    """Top-k keyword hit rate per method for the in_passage evidence strings."""
    out = {}
    targets = [r for r in detail if r["status"] == "in_passage"]
    for method in ("bm25", "builtin"):
        hits, secs, misses = 0, [], []
        for r in targets:
            a = time.perf_counter()
            got = store.keyword_search(r["string"], k, method=method)
            secs.append(time.perf_counter() - a)
            n = norm(r["string"])
            if any(n in norm(h.passage.text) for h in got):
                hits += 1
            else:
                misses.append(f'{r["fact"]}: {r["string"]}')
        secs.sort()
        out[method] = {"strings": len(targets), f"top{k}_hits": hits,
                       "hit_rate": round(hits / len(targets), 3) if targets else None,
                       "median_ms": round(1000 * secs[len(secs) // 2], 1) if secs else None,
                       "p95_ms": round(1000 * secs[int(len(secs) * 0.95)], 1) if secs else None,
                       "misses": misses}
        log(f"search probe {method}: {hits}/{len(targets)} strings in top {k}, "
            f"median {out[method]['median_ms']} ms")
    return out
