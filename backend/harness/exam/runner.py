"""Run the exam for one setup and write its run folder (HR-006)."""
from __future__ import annotations

import datetime as dt
import json
import platform
import re
from pathlib import Path

import yaml

from harness.exam import code_check
from harness.exam.facts import Fact, source_in_trail
from harness.exam.gradebook import answer_sha
from harness.frame import Frame, code_version
from harness.rails.spend import BudgetExceeded
from harness.rails.trace import Trace
from harness.types import Answer, Usage


def failed_answer(question: str, err: Exception) -> Answer:
    msg = f"[failed: {type(err).__name__}: {err}]"
    return Answer(question, msg, msg, [], [], Usage(), 0.0, 0.0, "", 0, "error")


def new_run_dir(results: Path, setup_name: str) -> Path:
    stamp = dt.datetime.now().strftime("%Y-%m-%d-%H%M%S")
    slug = re.sub(r"[^a-z0-9-]+", "-", setup_name.lower()).strip("-")
    d = results / "runs" / f"{stamp}-{slug}"
    d.mkdir(parents=True)
    return d


def done_ids(run_dir: Path) -> set[str]:
    f = run_dir / "answers.jsonl"
    if not f.exists():
        return set()
    return {json.loads(l)["fact_id"] for l in f.read_text().splitlines() if l.strip()}


def write_meta(run_dir: Path, frame: Frame, split: str, budget: float, extra: dict | None = None) -> None:
    meta_path = run_dir / "meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    meta.update({
        "kind": "exam", "setup": frame.setup.name, "setup_id": frame.setup.setup_id(),
        "split": split,
        "fingerprint": frame.setup.fingerprint(),
        "slots": frame.setup.slot_lines(),
        "model_ids": sorted({frame.model_id}),
        "prices": frame.spend.used or {frame.model_id: frame.spend.price(frame.model_id)},
        "budget_usd": budget, "code_version": code_version(frame.root),
        "python": platform.python_version(),
        "started": meta.get("started", dt.datetime.now().isoformat(timespec="seconds")),
        **(extra or {}),
    })
    meta_path.write_text(json.dumps(meta, indent=1))
    (run_dir / "setup.yaml").write_text(yaml.safe_dump(frame.setup.model_dump(), sort_keys=False))


def grade_answer(fact: Fact, answer) -> dict:
    """Code part of grading. Bryan's marks are joined later at score time."""
    cited = [c.source_file for c in answer.citations]
    sources_ok = any(source_in_trail(s, fact.trail) for s in cited)
    out = {"mode": fact.mode, "sources_ok": sources_ok,
           "cited_files": sorted(set(cited))}
    if fact.mode in ("code", "both"):
        cc = code_check.check(fact.values, answer.text)
        out["code"] = {"passed": cc.passed, "found": cc.found,
                       "missing": cc.missing, "skipped": cc.skipped}
    return out


def run_exam(frame: Frame, facts: list[Fact], run_dir: Path, log=print) -> Path:
    info = frame.ensure_index(log=log)
    log(f"index {info.fingerprint}: {'reused' if info.reused else 'built'}, {info.passages} passages")
    skip = done_ids(run_dir)
    traces = run_dir / "traces"
    with (run_dir / "answers.jsonl").open("a") as out:
        for i, fact in enumerate(facts, 1):
            if fact.id in skip:
                continue
            try:
                answer, trace = frame.ask(fact.question)
            except BudgetExceeded:
                raise
            except Exception as e:          # spec edge case: a failure is a wrong answer, not a gap
                answer, trace = failed_answer(fact.question, e), Trace(question=fact.question)
                trace.add("error", error=f"{type(e).__name__}: {e}")
            trace.save(traces / f"{fact.id}.json")
            row = {"fact_id": fact.id, "split": fact.split, "question": fact.question,
                   "answer": answer.text, "answer_sha": answer_sha(fact.id, answer.text),
                   "citations": [c.__dict__ for c in answer.citations],
                   "dropped_citations": answer.dropped_citations,
                   "usage": answer.usage.__dict__, "cost_usd": round(answer.cost_usd, 6),
                   "seconds": round(answer.seconds, 4), "steps": answer.steps,
                   "tool_calls": answer.tool_calls, "stop_reason": answer.stop_reason, "model_id": answer.model_id,
                   "queries": answer.queries,
                   "grade": grade_answer(fact, answer)}
            out.write(json.dumps(row) + "\n")
            out.flush()
            log(f"  [{i}/{len(facts)}] {fact.id} "
                f"{'code ok' if row['grade'].get('code', {}).get('passed') else ''}"
                f"{' sources ok' if row['grade']['sources_ok'] else ''}")
    meta = json.loads((run_dir / "meta.json").read_text())
    meta["finished"] = dt.datetime.now().isoformat(timespec="seconds")
    meta["index"] = {"fingerprint": info.fingerprint, "reused": info.reused, "passages": info.passages}
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    return run_dir
