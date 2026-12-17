"""Parse the whole corpus into the parse store, re-reading only what changed.

For each file under the corpus root:
  new        not in the files table yet                      -> parse
  changed    SHA-256 differs                                 -> parse again
  upgraded   same bytes, but its reader's version went up    -> parse again
  same       same bytes, same reader and version             -> keep
  forced     same, but --force asked for a new parse         -> parse again
  gone       in the files table, not on disk any more        -> rows deleted

A reader failure is logged with its error and the run carries on. The
coverage report (results/parse/) says what was parsed, failed or skipped."""
from __future__ import annotations

import csv
import fnmatch
import json
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from harness.parse.engine import make_context, parse_bytes
from harness.parse.model import ReadError
from harness.parse.readers.base import load_readers, pick
from harness.parse.sniff import sniff
from harness.parse.store import ParseStore, sha256
from harness.parse.textcodec import garbage_ratio
from harness.parse.vision import make_image_reader

GARBAGE_LIMIT = 0.02


@dataclass
class RunResult:
    changes: Counter = field(default_factory=Counter)      # new / changed / upgraded / same / gone
    seconds: float = 0.0
    cost_usd: float = 0.0
    vision_calls: int = 0
    vision_cache_hits: int = 0
    vision_stopped: str | None = None                        # why vision calls stopped early, if they did


def store_path(root: Path, vision: str) -> Path:
    return root / ".harness" / "parse" / f"own_readers-{vision}" / "parse.sqlite"


def corpus(root: Path, base: str, only: str | None) -> list[str]:
    files = sorted(str(p.relative_to(root)) for p in (root / base).rglob("*") if p.is_file())
    return [f for f in files if fnmatch.fnmatch(f, only)] if only else files


def run(root: Path, vision: str = "standin", only: str | None = None, force: bool = False,
        base: str = "data/raw", cap_usd: float = 2.0, log=print,
        spend=None) -> tuple[ParseStore, RunResult]:
    load_readers()
    store = ParseStore(store_path(root, vision))
    images = make_image_reader(root, vision, cap_usd, spend=spend)
    ctx = make_context(root, images)
    known = store.known()
    files = corpus(root, base, only)
    res = RunResult()
    t0 = time.perf_counter()
    on_disk = set(files)
    if not only:
        for path in [p for p in known if p not in on_disk]:
            store.drop(path)
            res.changes["gone"] += 1
    for i, rel in enumerate(files, 1):
        data = (root / rel).read_bytes()
        digest = sha256(data)
        kind = sniff(data, Path(rel).name)
        r = pick(rel, data, kind, ctx) if kind != "empty" else None
        rname, rver = (r.name, r.version) if r else ("none", 0)
        old = known.get(rel)
        if old is None:
            change = "new"
        elif old[0] != digest:
            change = "changed"
        elif (old[1], old[2]) != (rname, rver):
            change = "upgraded"
        else:
            change = "same"
        if change == "same" and not force:
            res.changes["same"] += 1
            continue
        res.changes["forced" if change == "same" else change] += 1
        t1 = time.perf_counter()
        try:
            parsed, kind, rname, rver = parse_bytes(data, rel, ctx)
            status = "skipped" if rname == "none" else "parsed"
            error = None
        except ReadError as e:
            parsed, status, error = None, "failed", str(e)[:500]
        store.save(rel, digest, len(data), kind, rname, rver, status, parsed, error, time.perf_counter() - t1)
        if parsed is not None:
            res.cost_usd += parsed.cost_usd
        if i % 500 == 0:
            store.commit()
            log(f"  {i}/{len(files)} files")
    store.commit()
    res.seconds = time.perf_counter() - t0
    if images is not None:
        res.vision_calls, res.vision_cache_hits = images.calls, images.cache_hits
        res.vision_stopped = images.stopped
    return store, res


def coverage(store: ParseStore, res: RunResult, out_dir: Path, vision: str) -> dict:
    """Write coverage.csv and summary.json; return the summary."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = store.db.execute("SELECT path, sniffed, reader, reader_version, status, blocks, tables, rows, "
                            "notes, error, cost_usd, seconds FROM files ORDER BY path").fetchall()
    with (out_dir / "coverage.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["path", "type", "reader", "reader_version", "status", "blocks", "tables", "rows",
                    "notes", "error", "seconds"])
        for r in rows:
            notes = json.loads(r[8]) if r[8] else []
            w.writerow([*r[:8], " | ".join(notes)[:300], r[9] or "", r[11]])
    status = Counter(r[4] for r in rows)
    by_reader: dict[str, dict] = {}
    for r in rows:
        d = by_reader.setdefault(r[2] or "none", {"files": 0, "failed": 0, "blocks": 0, "rows": 0, "version": r[3]})
        d["files"] += 1
        d["failed"] += r[4] == "failed"
        d["blocks"] += r[5]
        d["rows"] += r[7]
    garbage = []
    for path, text in store.db.execute("SELECT path, group_concat(text, char(10)) FROM blocks GROUP BY path"):
        g = garbage_ratio(text or "")
        if g > GARBAGE_LIMIT:
            garbage.append({"path": path, "garbage_share": round(g, 4)})
    tagged = Counter()
    for (tags,) in store.db.execute("SELECT tags FROM blocks WHERE tags IS NOT NULL"):
        for t in json.loads(tags):
            if t in ("machine-read", "stand-in", "needs-image-reader", "hidden-text", "html-only-text",
                     "deleted", "draft", "tracked-insert", "tracked-delete", "hidden-sheet", "crossed-out",
                     "unclear"):
                tagged[t] += 1
    summary = {
        "vision": vision,
        "files": len(rows), "status": dict(status),
        "blocks": sum(r[5] for r in rows), "tables": sum(r[6] for r in rows), "rows": sum(r[7] for r in rows),
        "changes_this_run": dict(res.changes), "seconds_this_run": round(res.seconds, 1),
        "vision_cost_usd_this_run": round(res.cost_usd, 4),
        "vision_calls_this_run": res.vision_calls, "vision_cache_hits_this_run": res.vision_cache_hits,
        "failed": [{"path": r[0], "type": r[1], "error": r[9]} for r in rows if r[4] == "failed"],
        "skipped": [{"path": r[0], "type": r[1], "why": (json.loads(r[8]) if r[8] else ["no reader"])[0]}
                    for r in rows if r[4] == "skipped"],
        "garbage_over_2pct": garbage,
        "block_tags": dict(tagged),
        "by_reader": dict(sorted(by_reader.items())),
        "by_type": dict(Counter(r[1] for r in rows).most_common()),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False))
    return summary
