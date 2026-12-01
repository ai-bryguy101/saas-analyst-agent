"""Scores, leaderboard and comparison (US2, US3). Scores are always
recomputed from the run folders plus Bryan's marks, so a mark he adds later
updates every scorecard and the leaderboard."""
from __future__ import annotations

import csv
import json
import statistics
from dataclasses import dataclass
from pathlib import Path

from harness.exam.gradebook import GradeBook
from harness.slots import SLOTS


def verdict(row: dict, book: GradeBook) -> tuple[str, str]:
    """right | wrong | pending, with the reason. An answer with no surviving
    citation is wrong whatever it says (constitution I: evidence)."""
    g = row["grade"]
    if not row["citations"]:
        return "wrong", "no citations"
    code_ok = g.get("code", {}).get("passed")
    if g["mode"] == "code":
        return ("right", "code check") if code_ok else ("wrong", "missing " + ", ".join(g["code"]["missing"][:3]))
    if g["mode"] == "both" and not code_ok:
        return "wrong", "missing " + ", ".join(g["code"]["missing"][:3])
    m = book.get(row["fact_id"], row["answer_sha"])
    if m is None:
        return "pending", "waiting for your mark"
    return m.mark, f"your mark{': ' + m.note if m.note else ''}"


def load_rows(run_dir: Path) -> list[dict]:
    f = run_dir / "answers.jsonl"
    return [json.loads(l) for l in f.read_text().splitlines() if l.strip()] if f.exists() else []


def pctl(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def score_run(run_dir: Path, book: GradeBook) -> dict:
    rows = load_rows(run_dir)
    meta = json.loads((run_dir / "meta.json").read_text())
    by_split = {"tuning": {"right": 0, "pending": 0, "n": 0},
                "heldout": {"right": 0, "pending": 0, "n": 0}}
    per_fact = {}
    for r in rows:
        v, why = verdict(r, book)
        per_fact[r["fact_id"]] = {"verdict": v, "why": why, "sources_ok": r["grade"]["sources_ok"]}
        s = by_split[r["split"]]
        s["n"] += 1
        s["right"] += v == "right"
        s["pending"] += v == "pending"
    n = len(rows)
    secs = [r["seconds"] for r in rows]
    cost = sum(r["cost_usd"] for r in rows)
    return {
        "run_id": run_dir.name, "setup": meta["setup"], "started": meta.get("started", ""),
        "code_version": meta.get("code_version", ""), "fingerprint": meta.get("fingerprint", ""),
        "answered": n,
        "right": sum(s["right"] for s in by_split.values()),
        "pending": sum(s["pending"] for s in by_split.values()),
        "tuning": by_split["tuning"], "heldout": by_split["heldout"],
        "sources_ok_pct": round(100 * sum(r["grade"]["sources_ok"] for r in rows) / n, 1) if n else 0.0,
        "cost_total_usd": round(cost, 6),
        "cost_per_question_usd": round(cost / n, 6) if n else 0.0,
        "median_s": round(statistics.median(secs), 3) if secs else 0.0,
        "p95_s": round(pctl(secs, 0.95), 3),
        "per_fact": per_fact,
    }


def run_dirs(results: Path) -> list[Path]:
    d = results / "runs"
    return sorted(p for p in d.iterdir() if (p / "meta.json").exists()) if d.exists() else []


def find_run(results: Path, ref: str) -> Path:
    """A run id, or a setup name (its latest run)."""
    runs = run_dirs(results)
    for p in runs:
        if p.name == ref:
            return p
    named = [p for p in runs if json.loads((p / "meta.json").read_text())["setup"] == ref]
    if named:
        return named[-1]
    raise LookupError(f"no run or setup called {ref!r} under {results / 'runs'}")


LEADER_COLS = ["run_id", "setup_label", "setup_id", "setup", "code_version", "answered", "right", "pending",
               "tuning_right", "tuning_n", "heldout_right", "heldout_n",
               "sources_ok_pct", "cost_per_question_usd", "median_s", "p95_s",
               "thumbs_up", "thumbs_n"]


def real_use_ratings(results: Path) -> dict[str, tuple[int, int]]:
    f = results / "real-use.jsonl"
    out: dict[str, list[int]] = {}
    if f.exists():
        for line in f.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("rating") in ("up", "down"):
                t = out.setdefault(r["setup"], [0, 0])
                t[0] += r["rating"] == "up"
                t[1] += 1
    return {k: (v[0], v[1]) for k, v in out.items()}


def run_setup_id(run_dir: Path) -> str:
    meta = json.loads((run_dir / "meta.json").read_text())
    if meta.get("setup_id"):
        return meta["setup_id"]
    from harness.runlog import setup_for_run      # runs from before setup IDs
    return setup_for_run(run_dir).setup_id()


def rebuild_leaderboard(results: Path, book: GradeBook) -> list[dict]:
    from harness.runlog import label_of
    ratings = real_use_ratings(results)
    rows = []
    for d in run_dirs(results):
        s = score_run(d, book)
        (d / "scores.json").write_text(json.dumps(s, indent=1))
        up, n = ratings.get(s["setup"], (0, 0))
        sid = run_setup_id(d)
        rows.append({"run_id": s["run_id"], "setup_label": label_of(results, sid),
                     "setup_id": sid, "setup": s["setup"], "code_version": s["code_version"],
                     "answered": s["answered"], "right": s["right"], "pending": s["pending"],
                     "tuning_right": s["tuning"]["right"], "tuning_n": s["tuning"]["n"],
                     "heldout_right": s["heldout"]["right"], "heldout_n": s["heldout"]["n"],
                     "sources_ok_pct": s["sources_ok_pct"],
                     "cost_per_question_usd": s["cost_per_question_usd"],
                     "median_s": s["median_s"], "p95_s": s["p95_s"],
                     "thumbs_up": up, "thumbs_n": n})
    results.mkdir(parents=True, exist_ok=True)
    with (results / "leaderboard.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, LEADER_COLS)
        w.writeheader()
        w.writerows(rows)
    return rows


def scorecard_text(s: dict) -> str:
    t, h = s["tuning"], s["heldout"]
    lines = [
        f"Scorecard: {s['setup']}  ({s['run_id']})",
        f"  Right answers   {s['right']} of {s['answered']}"
        + (f"   ({s['pending']} waiting for your mark: run `harness grade`)" if s["pending"] else ""),
        f"    tuning        {t['right']} of {t['n']}",
        f"    held-out      {h['right']} of {h['n']}",
        f"  Right sources   {s['sources_ok_pct']}% cite a file in the fact's trail",
        f"  Cost            ${s['cost_per_question_usd']:.4f} per question, ${s['cost_total_usd']:.4f} total",
        f"  Speed           median {s['median_s']} s, slowest 5% {s['p95_s']} s",
    ]
    return "\n".join(lines)


def compare_text(results: Path, refs: list[str], book: GradeBook) -> str:
    dirs = [find_run(results, r) for r in refs]
    scores = [score_run(d, book) for d in dirs]
    metas = [json.loads((d / "meta.json").read_text()) for d in dirs]
    ratings = real_use_ratings(results)
    width = max(18, *(len(s["setup"]) + 2 for s in scores))
    head = "".ljust(22) + "".join(s["setup"][: width - 2].ljust(width) for s in scores)
    def row(label, vals):
        return label.ljust(22) + "".join(str(v).ljust(width) for v in vals)
    from harness.runlog import label_of
    out = [head, row("run", [s["run_id"][:17] for s in scores])]
    out.append(row("setup id", [f"{label_of(results, run_setup_id(d))} {run_setup_id(d)}" for d in dirs]))
    out.append(row("right answers", [f"{s['right']}/{s['answered']}" + (f" (+{s['pending']} to mark)" if s["pending"] else "") for s in scores]))
    out.append(row("  tuning", [f"{s['tuning']['right']}/{s['tuning']['n']}" for s in scores]))
    out.append(row("  held-out", [f"{s['heldout']['right']}/{s['heldout']['n']}" for s in scores]))
    out.append(row("right sources", [f"{s['sources_ok_pct']}%" for s in scores]))
    out.append(row("cost / question", [f"${s['cost_per_question_usd']:.4f}" for s in scores]))
    out.append(row("median seconds", [s["median_s"] for s in scores]))
    out.append(row("thumbs up (real use)", [
        (lambda r: f"{r[0]}/{r[1]}" if r[1] else "none yet")(ratings.get(s["setup"], (0, 0))) for s in scores]))
    out.append("")
    out.append("Slots that differ:")
    any_diff = False
    for slot in SLOTS:
        vals = [m["slots"].get(slot, "?") for m in metas]
        if len(set(vals)) > 1:
            any_diff = True
            out.append(row(f"  {slot}", vals))
    if not any_diff:
        out.append("  none: same parts in every slot")
    return "\n".join(out)
