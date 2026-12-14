"""Harness tests (spec 002). Run from the repo root:
    PYTHONPATH=backend python3 -m unittest discover -s backend/tests -v
Everything here is free: stand-in parts only, no network."""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HARNESS_RESULTS"] = str(Path(self.tmp.name) / "results")
        os.environ["HARNESS_INDEXES"] = str(Path(self.tmp.name) / "indexes")

    def tearDown(self):
        os.environ.pop("HARNESS_RESULTS", None)
        os.environ.pop("HARNESS_INDEXES", None)
        self.tmp.cleanup()

    def cli(self, *args) -> tuple[int, str]:
        from harness.cli import main
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(list(args))
        return code, buf.getvalue()


class SetupTests(Env):
    def base(self):
        import yaml
        return yaml.safe_load((ROOT / "setups/stand-in-empty.yaml").read_text())

    def test_unknown_part_lists_known_parts(self):
        from harness.setup import SetupError, parse_setup
        d = self.base(); d["parts"]["retriever"] = "nope"
        with self.assertRaises(SetupError) as e:
            parse_setup(d)
        self.assertIn("keyword", str(e.exception))
        self.assertIn("vector", str(e.exception))

    def test_every_slot_must_be_filled(self):
        from harness.setup import SetupError, parse_setup
        d = self.base(); del d["parts"]["reranker"]
        with self.assertRaises(SetupError):
            parse_setup(d)

    def test_part_settings_are_checked(self):
        from harness.setup import SetupError, parse_setup
        d = self.base(); d["parts"]["chunker"] = {"part": "fixed_window", "sise": 400}
        with self.assertRaises(SetupError) as e:
            parse_setup(d)
        self.assertIn("sise", str(e.exception))

    def test_fingerprint_changes_only_for_ingest_slots(self):
        from harness.setup import parse_setup
        a = parse_setup(self.base())
        d = self.base(); d["parts"]["loop"] = "one_shot"
        self.assertEqual(a.fingerprint(), parse_setup(d).fingerprint())
        d = self.base(); d["parts"]["chunker"] = {"part": "fixed_window", "size": 300}
        self.assertNotEqual(a.fingerprint(), parse_setup(d).fingerprint())


class RailTests(unittest.TestCase):
    def test_sql_guard(self):
        from harness.rails.sql_guard import SqlGuard, SqlRejected
        g = SqlGuard(allowed_tables={"analytics.invoice", "analytics.account"})
        g.check("SELECT count(*) FROM analytics.invoice WHERE amount > 0")
        g.check("WITH x AS (SELECT * FROM analytics.account) SELECT * FROM x")
        g.check("select 'drop table' as s from analytics.invoice")    # keyword inside a string
        for bad in ["DELETE FROM analytics.invoice",
                    "SELECT 1; DROP TABLE analytics.invoice",
                    "SELECT * FROM app.invite",
                    "SELECT pg_read_file('/etc/passwd') FROM analytics.invoice",
                    "COPY analytics.invoice TO '/tmp/x'",
                    "SELECT * FROM analytics.invoice /* */ ; UPDATE analytics.invoice SET a=1"]:
            with self.assertRaises(SqlRejected, msg=bad):
                g.check(bad)

    def test_citation_rail_drops_unfetched(self):
        from harness.rails.citations import check
        from harness.types import Passage
        p = Passage("a.csv#whole", "a.csv", "whole file", "x")
        text, kept, dropped = check("ARR is $5 [cite:a.csv#whole] and $6 [cite:b.csv#whole].",
                                    {"a.csv#whole"}, lambda i: p if i == p.id else None)
        self.assertEqual([c.passage_id for c in kept], ["a.csv#whole"])
        self.assertEqual(dropped, ["b.csv#whole"])
        self.assertEqual(text, "ARR is $5 [1] and $6.")

    def test_spend_meter(self):
        from harness.rails.spend import BudgetExceeded, SpendMeter, UnknownPrice
        prices = {"m": {"input": 1.0, "output": 5.0}, "free": {"input": 0, "output": 0}}
        s = SpendMeter(prices, run_cap_usd=0.01)
        s.check("free", 10**9, 10**9)
        s.check("m", 1000, 1000)                     # $0.006
        with self.assertRaises(BudgetExceeded):
            s.check("m", 10_000, 1000)               # $0.015
        with self.assertRaises(UnknownPrice):
            s.check("unpriced", 1, 1)


class CodeCheckTests(unittest.TestCase):
    def test_numbers_dates_and_traps(self):
        from harness.exam.code_check import check
        v = {"board": 30363585.31, "finance": 29553859.06, "gap": 809726.25}
        self.assertTrue(check(v, "Board $30.36 million vs finance $29,553,859, gap $809,726").passed)
        self.assertTrue(check(v, "Board $30.36M vs finance $29,553,859, a gap of about $0.81M").passed)
        self.assertFalse(check(v, "Board $30.36 million vs finance $29,553,859").passed)
        d = {"go_live": "2015-05-01", "naive": "2011-04-30"}
        self.assertTrue(check(d, "Go-live was May 1, 2015.").passed)     # trap value is optional
        t = {"deleted_local": "2019-10-30T17:31:04"}
        self.assertTrue(check(t, "at 5:31 PM on October 30, 2019").passed)
        self.assertFalse(check(t, "on October 30, 2019").passed)


class AnswerKeyTests(unittest.TestCase):
    """The Dec 14 answer key fixes (GF04, GF05, GF15) must hold."""

    def test_gf04_key_answer_passes_its_own_values(self):
        from harness.exam.code_check import check
        from harness.exam.facts import load_facts
        gf04 = next(f for f in load_facts() if f.id == "GF04")
        self.assertEqual(gf04.mode, "both")
        self.assertTrue(check(gf04.values, gf04.answer).passed)

    def test_dec14_key_fixes(self):
        from harness.exam.facts import load_facts
        facts = {f.id: f for f in load_facts()}
        gf04, gf05, gf15 = facts["GF04"], facts["GF05"], facts["GF15"]
        self.assertNotIn("contracts", gf04.values)            # count can't be rebuilt from the documents
        self.assertFalse(any("Opportunity.csv" in t for t in gf04.trail))
        self.assertIn("credit_note", gf05.answer)             # refunds of imported rows are dollars too
        self.assertIn("after removing repeated deliveries", gf15.answer)
        self.assertNotIn("before de-duplicating", gf15.answer)


class ExamTests(Env):
    def test_hc001_empty_scores_zero_and_perfect_52(self):
        from harness import results as res
        from harness.exam.gradebook import GradeBook
        from harness.paths import results_dir
        code, out = self.cli("exam", str(ROOT / "setups/stand-in-empty.yaml"))
        self.assertEqual(code, 0, out)
        self.assertIn("Right answers   0 of 52", out)
        code, out = self.cli("exam", str(ROOT / "setups/stand-in-perfect.yaml"))
        self.assertEqual(code, 0, out)
        book = GradeBook(results_dir() / "grades.jsonl")
        run = res.find_run(results_dir(), "stand-in-perfect")
        s = res.score_run(run, book)
        self.assertEqual(s["right"] + s["pending"], 52)
        self.assertEqual(s["sources_ok_pct"], 100.0)
        self.assertEqual((s["tuning"]["n"], s["heldout"]["n"]), (37, 15))
        for row in res.load_rows(run):                 # Bryan marks the written answers
            if res.verdict(row, book)[0] == "pending":
                book.mark(row["fact_id"], row["answer_sha"], "right", "test", run.name)
        self.assertEqual(res.score_run(run, book)["right"], 52)

    def test_marks_carry_to_identical_answers_and_resume(self):
        from harness import results as res
        from harness.exam.gradebook import GradeBook
        from harness.paths import results_dir
        self.cli("exam", str(ROOT / "setups/stand-in-perfect.yaml"), "--only", "GF01,GF03")
        code, out = self.cli("grade", "--run", "stand-in-perfect", "--fact", "GF01", "--mark", "right")
        self.assertEqual(code, 0, out)
        run1 = res.find_run(results_dir(), "stand-in-perfect")
        self.assertEqual(res.score_run(run1, GradeBook(results_dir() / "grades.jsonl"))["right"], 1)
        self.cli("exam", str(ROOT / "setups/stand-in-perfect-one-shot.yaml"), "--only", "GF01")
        run2 = res.find_run(results_dir(), "stand-in-perfect-one-shot")
        rows = res.load_rows(run2)
        self.assertEqual(len(rows), 1)
        book = GradeBook(results_dir() / "grades.jsonl")
        if rows[0]["citations"]:          # same words, so Bryan's mark is reused
            self.assertEqual(res.verdict(rows[0], book)[0], "right")
        else:
            self.assertEqual(res.verdict(rows[0], book)[1], "no citations")
        # resume: a finished run answers nothing new
        self.cli("exam", str(ROOT / "setups/stand-in-perfect.yaml"), "--only", "GF01,GF03",
                 "--resume", run1.name)
        self.assertEqual(len(res.load_rows(run1)), 2)

    def test_compare_shows_slot_difference(self):
        self.cli("exam", str(ROOT / "setups/stand-in-perfect.yaml"), "--only", "GF04")
        self.cli("exam", str(ROOT / "setups/stand-in-perfect-one-shot.yaml"), "--only", "GF04")
        code, out = self.cli("compare", "stand-in-perfect", "stand-in-perfect-one-shot")
        self.assertEqual(code, 0)
        self.assertIn("loop", out)
        self.assertIn("one_shot", out)
        self.assertTrue((Path(os.environ["HARNESS_RESULTS"]) / "leaderboard.csv").exists())

    def test_index_reused_for_same_fingerprint(self):
        from harness.frame import Frame
        from harness.setup import load_setup
        f1 = Frame(load_setup(ROOT / "setups/stand-in-perfect.yaml"))
        self.assertFalse(f1.ensure_index(log=lambda *_: None).reused)
        f2 = Frame(load_setup(ROOT / "setups/stand-in-perfect-one-shot.yaml"))
        self.assertTrue(f2.ensure_index(log=lambda *_: None).reused)

    def test_ask_logs_real_use_with_rating(self):
        code, out = self.cli("ask", str(ROOT / "setups/stand-in-perfect.yaml"),
                             "What unit are billing v3 invoice amounts in?", "--rate", "up")
        self.assertEqual(code, 0, out)
        self.assertIn("[1]", out)
        log = Path(os.environ["HARNESS_RESULTS"]) / "real-use.jsonl"
        row = json.loads(log.read_text().splitlines()[0])
        self.assertEqual(row["rating"], "up")
        self.assertEqual(row["setup"], "stand-in-perfect")


class RunLogTests(Env):
    """US7 / HR-010 / HR-011: Bryan's run logger (L1 A, L2 C; L3 narrowed Dec 2 to right or not, cost, seconds)."""

    def base(self):
        import yaml
        return yaml.safe_load((ROOT / "setups/stand-in-perfect.yaml").read_text())

    def db(self):
        import sqlite3
        con = sqlite3.connect(Path(os.environ["HARNESS_RESULTS"]) / "agent_log.sqlite")
        con.row_factory = sqlite3.Row
        return con

    def test_setup_id_follows_parts_not_name(self):
        from harness.setup import parse_setup
        a = parse_setup(self.base())
        d = self.base(); d["name"] = "renamed"; d["description"] = "other words"
        self.assertEqual(a.setup_id(), parse_setup(d).setup_id())
        d = self.base(); d["parts"]["chunker"] = {"part": "whole_file", "max_tokens": 2000}
        self.assertEqual(a.setup_id(), parse_setup(d).setup_id())     # writing out a default
        d = self.base(); d["parts"]["chunker"] = {"part": "whole_file", "max_tokens": 1000}
        self.assertNotEqual(a.setup_id(), parse_setup(d).setup_id())
        d = self.base(); d["run"] = {"max_steps": 3}
        self.assertNotEqual(a.setup_id(), parse_setup(d).setup_id())
        self.assertRegex(a.setup_id(), r"^s-[0-9a-f]{8}$")

    def test_key_gives_labels_in_order_and_catches_a_clash(self):
        import yaml
        from harness import runlog
        from harness.paths import results_dir
        from harness.setup import parse_setup
        a = parse_setup(self.base())
        d = self.base(); d["parts"]["loop"] = "one_shot"
        b = parse_setup(d)
        self.assertEqual(runlog.register(results_dir(), a)[1], "S001")
        self.assertEqual(runlog.register(results_dir(), b)[1], "S002")
        self.assertEqual(runlog.register(results_dir(), a)[1], "S001")    # same parts, same label
        key = results_dir() / "setups" / f"{a.setup_id()}.yaml"
        k = yaml.safe_load(key.read_text())
        self.assertEqual(k["canonical"]["parts"]["llm"]["part"], "stand_in_perfect")
        k["canonical"]["parts"]["llm"]["part"] = "something_else"      # a hash pointing at other parts
        key.write_text(yaml.safe_dump(k))
        with self.assertRaises(runlog.SetupKeyError):
            runlog.register(results_dir(), a)
        csv_text = (results_dir() / "setup-key.csv").read_text()
        self.assertIn("S002", csv_text)

    def test_exam_writes_a_row_per_answer_and_marks_update_it(self):
        code, out = self.cli("exam", str(ROOT / "setups/stand-in-perfect.yaml"), "--only", "GF01,GF12")
        self.assertEqual(code, 0, out)
        self.assertIn("Logged", out)
        con = self.db()
        rows = {r["fact_id"]: r for r in con.execute("SELECT * FROM answers")}
        self.assertEqual(set(rows), {"GF01", "GF12"})
        self.assertEqual(rows["GF12"]["satisfactory"], "yes")              # code check
        self.assertEqual(rows["GF01"]["satisfactory"], "pending")          # waits for his mark
        self.assertGreaterEqual(rows["GF01"]["seconds"], 0)
        cols = {c[1] for c in con.execute("PRAGMA table_info(answers)")}
        self.assertEqual(cols, {"answer_id", "setup_id", "kind", "fact_id", "answered_at",
                                "answer_sha", "satisfactory", "cost_usd", "seconds"})   # L3, Dec 2
        label = con.execute("SELECT label FROM setups WHERE setup_id = ?",
                            (rows["GF01"]["setup_id"],)).fetchone()[0]
        self.assertEqual(label, "S001")
        con.close()
        self.cli("grade", "--run", "stand-in-perfect", "--fact", "GF01", "--mark", "wrong")
        con = self.db()
        r = con.execute("SELECT satisfactory FROM answers WHERE fact_id='GF01'").fetchone()
        self.assertEqual(r[0], "no")
        con.close()
        # resume rewrites the run's rows instead of adding copies
        self.cli("exam", str(ROOT / "setups/stand-in-perfect.yaml"), "--only", "GF01,GF12",
                 "--resume", "stand-in-perfect")
        con = self.db()
        self.assertEqual(con.execute("SELECT count(*) FROM answers").fetchone()[0], 2)
        con.close()

    def test_ask_rows_rebuild_and_foreign_key(self):
        import sqlite3
        self.cli("exam", str(ROOT / "setups/stand-in-empty.yaml"), "--only", "GF03")
        self.cli("ask", str(ROOT / "setups/stand-in-perfect.yaml"),
                 "What unit are billing v3 invoice amounts in?", "--rate", "down")
        con = self.db()
        a = con.execute("SELECT * FROM answers WHERE kind='ask'").fetchone()
        self.assertEqual(a["satisfactory"], "no")                           # his thumb
        before = {r["setup_id"]: r["label"] for r in con.execute("SELECT * FROM setups")}
        con.close()
        from harness import runlog
        from harness.paths import results_dir
        con = runlog.connect(results_dir())          # the writer turns foreign keys on
        with self.assertRaises(sqlite3.IntegrityError):
            con.execute("INSERT INTO answers (answer_id, setup_id, kind, answered_at, satisfactory,"
                        " cost_usd, seconds) VALUES ('x', 's-00000000', 'ask', 'now', 'yes', 0, 0)")
        con.close()
        code, out = self.cli("log", "rebuild")
        self.assertEqual(code, 0, out)
        self.assertIn("1 exam rows, 0 SQL exam rows, 1 ask rows", out)
        con = self.db()
        self.assertEqual({r["setup_id"]: r["label"] for r in con.execute("SELECT * FROM setups")}, before)
        self.assertEqual(con.execute("SELECT count(*) FROM answers").fetchone()[0], 2)
        con.close()
        code, out = self.cli("setups")
        self.assertIn("S002", out)


if __name__ == "__main__":
    unittest.main()


class LangGraphLoopTests(Env):
    """ADR-0018: the LangGraph loop must behave like tool_loop on the same
    parts and rails. Skipped when langgraph is not installed."""

    def setUp(self):
        super().setUp()
        try:
            import langgraph  # noqa: F401
        except ImportError:
            self.skipTest("langgraph not installed (pip install -e 'backend[langgraph]')")

    def frame(self, loop: str, settings: dict | None = None, spend=None):
        from harness.frame import Frame
        from harness.setup import load_setup
        s = load_setup(ROOT / "setups/stand-in-perfect.yaml")
        s.parts["loop"].part = loop
        s.parts["loop"].settings = settings or {}
        f = Frame(s, spend=spend)
        f.ensure_index(log=lambda *_: None)
        return f

    def test_same_answers_as_tool_loop(self):
        from harness.exam.facts import load_facts
        ours, lg = self.frame("tool_loop"), self.frame("langgraph", {"checkpoint": True})
        for fact in load_facts(ROOT):
            a, _ = ours.ask(fact.question)
            b, trace = lg.ask(fact.question)
            self.assertEqual((a.text, a.citations, a.steps, a.tool_calls, a.stop_reason),
                             (b.text, b.citations, b.steps, b.tool_calls, b.stop_reason), fact.id)
        graph = [s for s in trace.steps if s["kind"] == "graph"][0]
        self.assertEqual(graph["path"][0], "model")
        self.assertGreater(graph["checkpoints"], 0)

    def test_max_steps_stops_both_loops_the_same_way(self):
        from harness.types import ModelReply, ToolCall, Usage

        class Looper:                       # always asks for one more tool call
            model_id = "stand-in-perfect"

            def complete(self, system, messages, tools, max_tokens):
                return ModelReply("", [ToolCall("x", "search_docs", {"query": "churn"})],
                                  Usage(), "tool_use", self.model_id)
        out = []
        for loop in ("tool_loop", "langgraph"):
            f = self.frame(loop)
            f.parts["llm"] = Looper()
            a, _ = f.ask("Why do customers churn?")
            out.append((a.text, a.steps, a.stop_reason, a.tool_calls))
        self.assertEqual(out[0], out[1])
        self.assertEqual(out[1][1:3], (f.setup.run.max_steps, "max_steps"))

    def test_retries_a_failed_call_but_never_a_budget_stop(self):
        from harness.rails.spend import BudgetExceeded, SpendMeter
        from harness.types import ModelReply, Usage

        class Flaky:
            model_id = "stand-in-perfect"
            calls = 0

            def complete(self, system, messages, tools, max_tokens):
                Flaky.calls += 1
                if Flaky.calls == 1:
                    raise ConnectionError("timeout")
                return ModelReply("Fine.", [], Usage(), "end", self.model_id)
        f = self.frame("langgraph", {"retries": 1})
        f.parts["llm"] = Flaky()
        a, _ = f.ask("Why do customers churn?")
        self.assertEqual((a.raw_text, Flaky.calls), ("Fine.", 2))

        class Priced(Flaky):
            model_id = "m"
        class Counting(SpendMeter):
            checks = 0

            def check(self, *args):
                Counting.checks += 1
                super().check(*args)
        meter = Counting({"m": {"input": 1.0, "output": 5.0}}, run_cap_usd=0.0)
        f = self.frame("langgraph", {"retries": 3}, spend=meter)
        f.parts["llm"] = Priced()
        Flaky.calls = 0
        with self.assertRaises(BudgetExceeded):
            f.ask("Why do customers churn?")
        self.assertEqual((Flaky.calls, Counting.checks), (0, 1))   # stopped once, not retried
