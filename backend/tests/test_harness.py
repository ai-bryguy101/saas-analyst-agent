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
        v = {"board": 30363585.31, "finance": 29553859.06, "gap": 809726.25, "contracts": 38}
        self.assertTrue(check(v, "Board $30.36 million vs finance $29,553,859, gap $809,726, 38 contracts").passed)
        self.assertFalse(check(v, "Board $30.36 million vs finance $29,553,859").passed)
        d = {"go_live": "2015-05-01", "naive": "2011-04-30"}
        self.assertTrue(check(d, "Go-live was May 1, 2015.").passed)     # trap value is optional
        t = {"deleted_local": "2019-10-30T17:31:04"}
        self.assertTrue(check(t, "at 5:31 PM on October 30, 2019").passed)
        self.assertFalse(check(t, "on October 30, 2019").passed)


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


if __name__ == "__main__":
    unittest.main()
