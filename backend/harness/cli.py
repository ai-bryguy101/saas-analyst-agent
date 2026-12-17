"""harness: run one setup, score it, compare setups (spec 002).

  harness parts                      list every slot and the parts it can take
  harness check SETUP                check a setup file and show its fingerprint
  harness ask SETUP "question"       answer one question, then ask for a thumb
  harness exam SETUP                 run the 52-question exam, print the scorecard
  harness grade                      mark written answers right or wrong
  harness compare RUN_OR_SETUP ...   side by side, with the slots that differ
  harness leaderboard                rebuild and print results/leaderboard.csv
  harness setups                     the key: each setup ID and label, with its parts
  harness log                        summary of the run log (results/agent_log.sqlite)
  harness log rebuild                recreate the run log from the run folders
  harness sql-exam load              load the 10 exam tables into Postgres (HARNESS_PG_DSN)
  harness sql-exam freeze            run the gold SQL once and save the correct rows
  harness sql-exam run SETUP         run the 20-question SQL exam, score it, log it
                                     (a setup with sql.tables: analytics runs the real-table exam)
  harness sql-exam make-real SETUP   write the real-table SQL exam from the database (ADR-0023)
  harness sql-exam check-real SETUP  check it without a model: gold SQL, table finder recall
  harness parse                      parse data/raw into blocks and rows, then run the checks
  harness parse --vision haiku       same, with Haiku reading images (needs your key; cap $2)
  harness ingest SETUP               chunk, embed and load the parsed corpus into Postgres, then check it
  harness ingest SETUP --estimate    chunk only: passage counts and embedding cost, no database
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import textwrap

from harness import registry
from harness.exam.facts import load_facts, pick
from harness.exam.gradebook import GradeBook, answer_sha
from harness.exam.runner import new_run_dir, run_exam, write_meta
from harness.frame import Frame, code_version
from harness.paths import results_dir
from harness.rails.spend import (BudgetExceeded, SpendMeter, UnknownPrice, attach_spend, cost_of,
                                 ledger_meter, load_prices)
from harness import results as res
from harness import runlog
from harness.setup import SetupError, load_setup
from harness.slots import SLOTS
from harness.types import Usage


def _book():
    return GradeBook(results_dir() / "grades.jsonl")


def cmd_parts(a) -> int:
    for slot, info in SLOTS.items():
        print(f"{info.number:>2}. {info.title}  [{slot}, {info.side} side]")
        for name, cls in registry.known(slot).items():
            print(f"      {name:<18} {registry.describe(cls)}")
    return 0


def cmd_check(a) -> int:
    s = load_setup(a.setup)
    sid, label = runlog.register(results_dir(), s)
    print(f"{s.name}: ok, setup {label} ({sid}), index fingerprint {s.fingerprint()}")
    for slot, line in s.slot_lines().items():
        print(f"  {SLOTS[slot].number:>2} {slot:<10} {line}")
    print(f"     sql        {s.sql_line()}")
    return 0


def _frame(setup, budget: float) -> Frame:
    spend = SpendMeter(load_prices(), run_cap_usd=budget,
                       monthly_cap_usd=setup.budget.monthly_cap_usd,
                       ledger=results_dir() / "spend-ledger.csv")
    return Frame(setup, spend)


def _estimate(frame: Frame, n: int) -> float:
    b = frame.setup.budget
    per = cost_of(frame.spend.price(frame.model_id),
                  Usage(b.est_input_tokens_per_question, b.est_output_tokens_per_question))
    return per * n


def _gate(frame: Frame, n: int, budget: float) -> bool:
    """HR-009: paid runs show an estimate and need a budget flag that covers it."""
    est = _estimate(frame, n)
    if est == 0:
        return True
    print(f"Estimated cost: ${est:.4f} for {n} question(s) on {frame.model_id} "
          f"(my estimate from the setup's token guesses).")
    if budget < est:
        print(f"Not running. Pass --budget {max(est * 1.5, 0.01):.2f} (or more) to allow it.")
        return False
    return True


def sql_used_text(queries: list[dict]) -> str:
    """The SQL behind an answer, printed under it so a person can check it."""
    if not queries:
        return ""
    out = [f"\n  SQL used ({len(queries)} quer{'y' if len(queries) == 1 else 'ies'}):"]
    for i, q in enumerate(queries, 1):
        out.append(f"  --- query {i}: " + (f"{q['row_count']} row(s), {q['ms']} ms" if q["ok"]
                                         else f"failed: {q['error']}"))
        if q.get("plan"):
            out.append(textwrap.indent(q["plan"].strip(), "    # "))
        for w in q.get("plan_warnings") or []:
            out.append(f"    ! {w}")
        out.append(textwrap.indent(q["sql"].strip(), "    "))
        if q["ok"] and q["rows"]:
            out.append("    -> " + " | ".join(q["columns"]))
            out += ["       " + " | ".join(str(v) for v in r) for r in q["rows"][:5]]
            if q["row_count"] > 5:
                out.append(f"       ... {q['row_count'] - 5} more")
    return "\n".join(out)


def cmd_ask(a) -> int:
    setup = load_setup(a.setup)
    frame = _frame(setup, a.budget)
    if not _gate(frame, 1, a.budget):
        return 2
    info = frame.ensure_index()
    answer, trace = frame.ask(a.question)
    print("\n" + textwrap.fill(answer.text, 100, replace_whitespace=False) + "\n")
    for c in answer.citations:
        print(f"  [{c.n}] {c.source_file}  ({c.locator})")
    if answer.dropped_citations:
        print(f"  (removed {len(answer.dropped_citations)} citation(s) to passages it never fetched)")
    print(sql_used_text(answer.queries))
    print(f"\n  ${answer.cost_usd:.4f}, {answer.seconds:.2f} s, {answer.steps} step(s), setup {setup.name}")
    rating = None
    if not a.no_rate and sys.stdin.isatty():
        r = input("  Was this a good answer? [u]p / [d]own / Enter to skip: ").strip().lower()
        rating = {"u": "up", "up": "up", "y": "up", "d": "down", "down": "down", "n": "down"}.get(r)
    elif a.rate:
        rating = a.rate
    now = dt.datetime.now()
    stamp = now.strftime("%Y%m%d-%H%M%S-%f")
    tpath = results_dir() / "real-use-traces" / f"{stamp}.json"
    trace.save(tpath)
    sid, label = runlog.register(results_dir(), setup)
    row = {"at": now.isoformat(timespec="seconds"), "answer_id": f"ask/{stamp}",
           "setup": setup.name, "setup_id": sid, "fingerprint": info.fingerprint, "slots": setup.slot_lines(), "question": a.question,
           "answer": answer.text, "citations": [c.__dict__ for c in answer.citations],
           "dropped_citations": answer.dropped_citations, "usage": answer.usage.__dict__,
           "cost_usd": round(answer.cost_usd, 6), "seconds": round(answer.seconds, 4),
           "steps": answer.steps, "tool_calls": answer.tool_calls, "queries": answer.queries,
           "stop_reason": answer.stop_reason, "model_id": answer.model_id, "rating": rating,
           "code_version": code_version(frame.root),
           "trace": str(tpath.relative_to(results_dir()))}
    results_dir().mkdir(parents=True, exist_ok=True)
    with (results_dir() / "real-use.jsonl").open("a") as f:
        f.write(json.dumps(row) + "\n")
    runlog.log_ask(results_dir(), row)
    print(f"  Logged as setup {label} ({sid}).")
    return 0


def cmd_exam(a) -> int:
    setup = load_setup(a.setup)
    facts = pick(load_facts(), a.split, a.only.split(",") if a.only else None)
    frame = _frame(setup, a.budget)
    if not _gate(frame, len(facts), a.budget):
        return 2
    run_dir = res.find_run(results_dir(), a.resume) if a.resume else new_run_dir(results_dir(), setup.name)
    write_meta(run_dir, frame, a.split, a.budget)
    print(f"Exam: {len(facts)} questions, setup {setup.name}, run {run_dir.name}")
    sid, label = runlog.register(results_dir(), setup)
    try:
        run_exam(frame, facts, run_dir)
    except BudgetExceeded as e:
        n = runlog.log_exam_run(results_dir(), run_dir, _book())
        print(f"Stopped: {e}. Finished answers are saved and {n} logged; "
              f"continue with --resume {run_dir.name}")
        return 3
    book = _book()
    n = runlog.log_exam_run(results_dir(), run_dir, book)
    res.rebuild_leaderboard(results_dir(), book)
    print("\n" + res.scorecard_text(res.score_run(run_dir, book)))
    print(f"  Logged         {n} rows for setup {label} ({sid}) in results/{runlog.DB_NAME}")
    return 0


def _pending(book: GradeBook, run_ref: str | None):
    runs = [res.find_run(results_dir(), run_ref)] if run_ref else res.run_dirs(results_dir())
    facts = {f.id: f for f in load_facts()}
    seen = set()
    for d in runs:
        for row in res.load_rows(d):
            v, _ = res.verdict(row, book)
            key = (row["fact_id"], row["answer_sha"])
            if v == "pending" and key not in seen:
                seen.add(key)
                yield d, row, facts[row["fact_id"]]


def cmd_grade(a) -> int:
    book = _book()
    if a.mark:
        if not (a.fact and a.run):
            print("--mark needs --fact and --run")
            return 2
        d = res.find_run(results_dir(), a.run)
        rows = [r for r in res.load_rows(d) if r["fact_id"] == a.fact.upper()]
        if not rows:
            print(f"{a.fact} is not in run {d.name}")
            return 2
        book.mark(rows[0]["fact_id"], rows[0]["answer_sha"], a.mark, a.note or "", d.name)
        runlog.apply_mark(results_dir(), rows[0]["fact_id"], rows[0]["answer_sha"], book)
        res.rebuild_leaderboard(results_dir(), book)
        print(f"Marked {rows[0]['fact_id']} in {d.name} as {a.mark}.")
        return 0
    items = list(_pending(book, a.run))
    if not items:
        print("Nothing waiting for your mark.")
        return 0
    if a.list or not sys.stdin.isatty():
        print(f"{len(items)} answer(s) waiting for your mark:")
        for d, row, fact in items:
            print(f"  {row['fact_id']:<5} {d.name}  {fact.question}")
        print("Run `harness grade` in a terminal to mark them, or "
              "`harness grade --run RUN --fact GF01 --mark right --note \"...\"`.")
        return 0
    for i, (d, row, fact) in enumerate(items, 1):
        print("=" * 100)
        print(f"[{i}/{len(items)}] {fact.id} ({d.name})\nQ: {fact.question}\n")
        print("Answer key:\n" + textwrap.indent(textwrap.fill(fact.answer, 96), "  "))
        print("\nAgent's answer:\n" + textwrap.indent(textwrap.fill(row["answer"], 96, replace_whitespace=False), "  "))
        for c in row["citations"]:
            print(f"    [{c['n']}] {c['source_file']} ({c['locator']})")
        if "code" in row["grade"]:
            print(f"\n  Code check passed (values found: {len(row['grade']['code']['found'])})")
        r = input("\n[r]ight / [w]rong / [s]kip / [q]uit: ").strip().lower()
        if r.startswith("q"):
            break
        if r[:1] in ("r", "w"):
            note = input("Note (optional): ")
            m = "right" if r[0] == "r" else "wrong"
            book.mark(row["fact_id"], row["answer_sha"], m, note, d.name)
            runlog.apply_mark(results_dir(), row["fact_id"], row["answer_sha"], book)
    res.rebuild_leaderboard(results_dir(), book)
    print("Saved. Scorecards and the leaderboard are updated.")
    return 0


def cmd_compare(a) -> int:
    print(res.compare_text(results_dir(), a.runs, _book()))
    return 0


def cmd_leaderboard(a) -> int:
    rows = res.rebuild_leaderboard(results_dir(), _book())
    for r in rows:
        print(f"{r['run_id']:<40} right {r['right']}/{r['answered']}"
              f"{' +' + str(r['pending']) + ' to mark' if r['pending'] else '':<14} "
              f"sources {r['sources_ok_pct']}%  ${r['cost_per_question_usd']:.4f}/q  {r['median_s']} s")
    return 0


def cmd_setups(a) -> int:
    print(runlog.key_text(results_dir()))
    return 0


def cmd_log(a) -> int:
    if a.action == "rebuild":
        c = runlog.rebuild(results_dir(), _book())
        print(f"Rebuilt: {c['exam_rows']} exam rows, {c['sql_rows']} SQL exam rows, {c['ask_rows']} ask rows"
              + (f", {c['ask_skipped']} early ask rows skipped (no setup ID)" if c["ask_skipped"] else ""))
    print(runlog.summary_text(results_dir()))
    return 0


def cmd_sql_exam(a) -> int:
    from harness.paths import repo_root
    from harness.sqlexam import db, questions as sq, runner as sr, tables
    try:
        if a.action == "load":
            counts = tables.load(repo_root())
            print(f"Loaded {len(counts)} tables, {sum(counts.values()):,} rows, "
                  f"version {tables.tables_version(repo_root())}")
            return 0
        if a.action == "freeze":
            p = sq.freeze(repo_root())
            print(f"Froze the correct rows in {p.relative_to(repo_root())}")
            return 0
        if not a.setup:
            print(f"sql-exam {a.action} needs a setup file")
            return 2
        setup = load_setup(a.setup)
        if a.action in ("make-real", "check-real"):
            return _sql_real(a, setup)
        if setup.sql.tables == "analytics":       # the real-table exam (ADR-0023)
            from harness.sqlexam import realgen
            frame = _frame(setup, a.budget)
            frame.open_analytics()
            qs = realgen.load_questions(repo_root(), a.only.split(",") if a.only else None)
            expected = realgen.load_expected(repo_root(), qs, frame.analytics.sig)
        else:
            qs = sq.load_questions(repo_root(), a.only.split(",") if a.only else None)
            expected = sq.load_expected(repo_root(), qs)
            frame = _frame(setup, a.budget)
        if not _gate(frame, len(qs), a.budget):
            return 2
        run_dir = sr.new_run_dir(results_dir(), setup.name)
        sr.write_meta(run_dir, frame, expected, a.budget, len(qs))
        sid, label = runlog.register(results_dir(), setup)
        print(f"SQL exam: {len(qs)} questions, setup {setup.name}, run {run_dir.name}")
        try:
            sr.run_sql_exam(frame, qs, expected, run_dir)
        except BudgetExceeded as e:
            n = runlog.log_sql_run(results_dir(), run_dir)
            print(f"Stopped: {e}. {n} finished answers are saved and logged.")
            return 3
        n = runlog.log_sql_run(results_dir(), run_dir)
        print("\n" + sr.scorecard_text(run_dir))
        print(f"  Logged         {n} rows for setup {label} ({sid}) in results/{runlog.DB_NAME}")
        return 0
    except (db.NoDatabase, sq.NotFrozen) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def _sql_real(a, setup) -> int:
    """make-real: write the real-table SQL exam from the database. check-real:
    the checks that need no model (gold SQL still right, finder recall@k)."""
    from harness.analytics import Analytics
    from harness.paths import index_root, repo_root
    from harness.sqlexam import db, realgen
    if setup.sql.tables != "analytics":
        print("the setup needs `sql: {tables: analytics}`", file=sys.stderr)
        return 2
    frame = _frame(setup, 0.0)
    an = Analytics.open(setup, repo_root(), frame.parts["embedder"], index_root())
    if a.action == "make-real":
        with db.connect() as con:
            p = realgen.make(con, an, repo_root())
        print(f"Wrote the real-table SQL exam: {p.parent.relative_to(repo_root())} "
              f"({len(realgen.load_questions(repo_root()))} questions, tables {an.sig})")
        return 0
    qs = realgen.load_questions(repo_root(), a.only.split(",") if a.only else None)
    expected = realgen.load_expected(repo_root(), qs, an.sig)
    rep = realgen.check(an, qs, expected)
    rep.update(setup=setup.name, setup_id=setup.setup_id(), cards=len(an.cards), allowed=len(an.allowed))
    out = results_dir() / "sql_real_check"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{setup.name}.json").write_text(json.dumps(rep, indent=1) + "\n")
    print(f"Real-table SQL exam checks, setup {setup.name} ({setup.setup_id()})")
    print(f"  Questions          {rep['questions']}; gold SQL gives the frozen rows: {rep['gold_sql_ok']}")
    print(f"  Table cards        {rep['cards']} (allowlist {rep['allowed']} tables and views)")
    print("  Finder recall      " + ", ".join(f"{k} {v:.0%}" for k, v in rep["finder_recall"].items()))
    missed = [r for r in rep["rows"] if not r["finder_rank"] or r["finder_rank"] > an.find_k]
    for r in missed:
        print(f"    {r['id']} not in top {an.find_k}: {r['gold_table']}")
    return 0


def cmd_parse(a) -> int:
    """Parse the corpus (spec 003), write the coverage report, run the checks."""
    from pathlib import Path
    from harness.parse import checks, spotcheck
    from harness.parse.run import coverage, run
    from harness.paths import repo_root
    from harness.parse.vision import NoCredentials
    root = repo_root()
    out = Path(a.out) if a.out else results_dir() / "parse"
    print(f"Parsing data/raw with own_readers, vision={a.vision}"
          + (f", only {a.only}" if a.only else "") + (", forced" if a.force else ""))
    try:
        # Paid image reads count toward the monthly cap (ADR-0025). The
        # setup files' default cap is $10, the same as Budget().
        meter = ledger_meter() if a.vision == "haiku" else None
        store, rr = run(root, vision=a.vision, only=a.only, force=a.force, cap_usd=a.cap, spend=meter)
    except NoCredentials as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    s = coverage(store, rr, out, a.vision)
    ch = ", ".join(f"{k} {v:,}" for k, v in sorted(rr.changes.items()))
    print(f"  Files      {s['files']:,}  ({', '.join(f'{k} {v:,}' for k, v in s['status'].items())})")
    print(f"  This run   {ch}; {rr.seconds:.0f} s")
    print(f"  Kept       {s['blocks']:,} blocks, {s['tables']:,} tables, {s['rows']:,} rows")
    print(f"  Vision     ${rr.cost_usd:.4f} spent, {rr.vision_calls} calls, {rr.vision_cache_hits} from cache")
    if rr.vision_stopped:
        print(f"  STOPPED    vision calls stopped early: {rr.vision_stopped}")
    print(f"  Garbage    {len(s['garbage_over_2pct'])} files over {2}% bad characters")
    for f in s["failed"][:10]:
        print(f"  FAILED     {f['path']}: {f['error']}")
    if a.no_checks:
        return 0
    cc = checks.code_check(store, log=lambda m: print("  " + m))
    for f in cc["flags"]:
        print(f"    {f['file'].removeprefix('data/raw/')}: image says {f['image_says']}, "
              f"records say {f['records_say']} ({f['records_in'][0].removeprefix('data/raw/')})")
    fc = checks.fact_check(store, root / "data/exam/parse_evidence.yaml", log=lambda m: print("  " + m))
    for m in fc["misses"]:
        print(f"    {m['fact']} {m['status']}: {m['string']!r} in {m['file'].removeprefix('data/raw/')}")
    kc = checks.count_check(store, root, log=lambda m: print("  " + m))
    sp = spotcheck.write(store, root, out / "spotcheck.html")
    report = {"vision": a.vision, "code_check": cc, "fact_check": {k: v for k, v in fc.items() if k != "detail"},
              "count_check": kc}
    (out / "checks.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
    (out / "factcheck.json").write_text(json.dumps(fc["detail"], indent=1, ensure_ascii=False))
    print(f"  Reports    {out.relative_to(root) if out.is_relative_to(root) else out}/ "
          f"(coverage.csv, summary.json, checks.json, factcheck.json, {sp.name})")
    ok = not s["failed"] and fc["missing"] == 0 and kc["ok"] and not s["garbage_over_2pct"]
    return 0 if ok else 1


def cmd_ingest(a) -> int:
    """Chunk, embed and load into Postgres (spec 004), then run the checks."""
    from harness.ingest import build as ib
    from harness.paths import repo_root
    root = repo_root()
    setup = load_setup(a.setup)
    parts = {slot: registry.build(slot, c.part, c.settings) for slot, c in setup.parts.items()}
    # Paid embedding and image calls check and write the monthly ledger (ADR-0025).
    attach_spend(parts.values(), ledger_meter(monthly_cap_usd=setup.budget.monthly_cap_usd))
    out = results_dir() / "ingest"
    out.mkdir(parents=True, exist_ok=True)
    try:
        if a.estimate:
            r = ib.estimate(setup, parts, root, log=lambda m: print("  " + m))
            (out / f"estimate_{setup.name}.json").write_text(json.dumps(r, indent=1))
            return 0
        print(f"Ingest {setup.name} (index {setup.fingerprint()})")
        r = ib.build(setup, parts, root, fresh=a.fresh, tables_only=a.tables_only,
                     skip_tables=a.skip_tables, log=lambda m: print("  " + m))
    except ib.NoParseStore as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    detail = r.get("evidence", {}).pop("detail", None)
    (out / f"{setup.name}.json").write_text(json.dumps(r, indent=1, ensure_ascii=False, default=str))
    if detail:
        (out / f"{setup.name}_evidence.json").write_text(json.dumps(detail, indent=1, ensure_ascii=False))
    if "passages" in r:
        p = r["passages"]
        print(f"  Passages   {p['total']:,} ({', '.join(f'{k} {v:,}' for k, v in p['per_chunker'].items())})")
        c = r["coverage"]
        print(f"  Coverage   {c['blocks_in_passages']:,}/{c['blocks']:,} blocks in a passage")
        e = r["evidence"]
        print(f"  Evidence   {e['facts_findable']}/{e['facts']} facts; strings in one passage {e['in_passage']}, "
              f"in a SQL row {e['in_table']}, split {e['split']}, misread {e['misread']}, missing {e['missing']}")
    if "tables" in r:
        t = r["tables"]
        print(f"  Tables     {t['tables']:,} tables, {t['rows']:,} rows in schema {t['schema']}")
    print(f"  Report     results/ingest/{setup.name}.json")
    ok = (r.get("tables", {}).get("all_rows_loaded", True)
          and ("coverage" not in r or r["coverage"]["blocks_in_passages"] == r["coverage"]["blocks"]))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="harness", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("parts").set_defaults(fn=cmd_parts)
    c = sub.add_parser("check"); c.add_argument("setup"); c.set_defaults(fn=cmd_check)
    c = sub.add_parser("ask"); c.add_argument("setup"); c.add_argument("question")
    c.add_argument("--budget", type=float, default=0.0)
    c.add_argument("--no-rate", action="store_true")
    c.add_argument("--rate", choices=["up", "down"], help=argparse.SUPPRESS)
    c.set_defaults(fn=cmd_ask)
    c = sub.add_parser("exam"); c.add_argument("setup")
    c.add_argument("--split", choices=["all", "tuning", "heldout"], default="all")
    c.add_argument("--only", help="comma list of fact ids, e.g. GF01,GF04")
    c.add_argument("--budget", type=float, default=0.0, help="USD this run may spend")
    c.add_argument("--resume", help="run id to continue")
    c.set_defaults(fn=cmd_exam)
    c = sub.add_parser("grade"); c.add_argument("--run"); c.add_argument("--list", action="store_true")
    c.add_argument("--fact"); c.add_argument("--mark", choices=["right", "wrong"]); c.add_argument("--note")
    c.set_defaults(fn=cmd_grade)
    c = sub.add_parser("compare"); c.add_argument("runs", nargs="+"); c.set_defaults(fn=cmd_compare)
    sub.add_parser("leaderboard").set_defaults(fn=cmd_leaderboard)
    sub.add_parser("setups").set_defaults(fn=cmd_setups)
    c = sub.add_parser("log"); c.add_argument("action", nargs="?", choices=["rebuild"])
    c.set_defaults(fn=cmd_log)
    c = sub.add_parser("sql-exam", help="SQL exam: load | freeze | run SETUP | make-real SETUP | check-real SETUP")
    c.add_argument("action", choices=["load", "freeze", "run", "make-real", "check-real"])
    c.add_argument("setup", nargs="?")
    c.add_argument("--only", help="comma list of question ids, e.g. SQ01,SQ09")
    c.add_argument("--budget", type=float, default=0.0, help="USD this run may spend")
    c.set_defaults(fn=cmd_sql_exam)
    c = sub.add_parser("parse", help="parse data/raw into blocks and rows, then check them")
    c.add_argument("--vision", choices=["off", "standin", "haiku"], default="standin",
                   help="who reads images: off, stand-in results, or Haiku (your key)")
    c.add_argument("--only", help="glob of files to parse, e.g. 'data/raw/fax_server/*'")
    c.add_argument("--force", action="store_true", help="parse again even if nothing changed")
    c.add_argument("--cap", type=float, default=2.0, help="USD the image reader may spend (default 2)")
    c.add_argument("--out", help="report folder (default results/parse)")
    c.add_argument("--no-checks", action="store_true", help="skip the code, fact and count checks")
    c.set_defaults(fn=cmd_parse)
    c = sub.add_parser("ingest", help="chunk, embed and load into Postgres (HARNESS_PG_DSN), then check")
    c.add_argument("setup")
    c.add_argument("--estimate", action="store_true", help="chunk only: counts and embed cost, no database")
    c.add_argument("--fresh", action="store_true", help="drop this setup's passages and load them again")
    c.add_argument("--tables-only", action="store_true", help="load the SQL tables only")
    c.add_argument("--skip-tables", action="store_true", help="load the passages only")
    c.set_defaults(fn=cmd_ingest)
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except (SetupError, LookupError, UnknownPrice, BudgetExceeded, runlog.SetupKeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
