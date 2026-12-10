"""SQL exam, SQL shown beside answers, plan first and the table profiler
(spec 002 US8, ADR-0016, ADR-0017).

    PYTHONPATH=backend python3 -m unittest discover -s backend/tests -v

The first group needs nothing. The second group needs Postgres with the exam
tables loaded and HARNESS_PG_DSN set; without it those tests are skipped."""
from __future__ import annotations

import os
import sqlite3
import unittest
from pathlib import Path

from tests.test_harness import ROOT, Env

HAS_DB = bool(os.environ.get("HARNESS_PG_DSN"))


class CompareTests(unittest.TestCase):
    def c(self, got, want, **kw):
        from harness.sqlexam.compare import compare
        return compare(got, want, **kw).right

    def test_row_order_ignored_unless_ordered(self):
        want = [["a", 1], ["b", 2]]
        self.assertTrue(self.c([["b", 2], ["a", 1]], want))
        self.assertFalse(self.c([["b", 2], ["a", 1]], want, ordered=True))

    def test_column_order_names_and_extra_columns(self):
        self.assertTrue(self.c([[1, "a", "extra"], [2, "b", "x"]], [["a", 1], ["b", 2]]))
        self.assertFalse(self.c([["a"], ["b"]], [["a", 1], ["b", 2]]))

    def test_numeric_tolerance(self):
        self.assertTrue(self.c([[51919585.214]], [[51919585.21]]))
        self.assertTrue(self.c([["61.5"]], [[61.5]]))
        self.assertFalse(self.c([[61.6]], [[61.5]]))

    def test_cents_mistake_and_count_mistake_fail(self):
        self.assertFalse(self.c([[5191958521]], [[51919585.21]]))   # forgot / 100
        self.assertFalse(self.c([[9500]], [[9054]]))                  # forgot DISTINCT
        self.assertFalse(self.c([[1], [2]], [[1]]))                   # wrong row count

    def test_null_and_dates(self):
        self.assertTrue(self.c([[None]], [[None]]))
        self.assertFalse(self.c([[0]], [[None]]))
        self.assertTrue(self.c([["2023-12-01T00:00:00"]], [["2023-12-01"]]))


class SqlTextTests(unittest.TestCase):
    def test_extract_sql_and_plan(self):
        from harness.sqlexam.runner import extract_plan, extract_sql
        t = "PLAN:\nTables: a\nJoin: none\n\n```sql\nSELECT 1 FROM a;\n```\nthanks"
        self.assertEqual(extract_sql(t), "SELECT 1 FROM a")
        self.assertTrue(extract_plan(t).startswith("PLAN:"))
        self.assertEqual(extract_sql("Sure. SELECT 2"), "SELECT 2")

    def test_plan_check(self):
        from harness.sqlexam.runner import check_plan
        allowed = {"billing_customers", "tenants"}
        plan = "PLAN:\nTables: billing_customers (c), customers\nJoin: none"
        w = check_plan(plan, "SELECT 1 FROM billing_customers c JOIN tenants t ON true", allowed)
        self.assertTrue(any("does not exist: customers" in x for x in w))
        self.assertTrue(any("did not name: tenants" in x for x in w))
        self.assertEqual(check_plan("", "SELECT 1", allowed), ["no plan written"])

    def test_guard_reads_every_table(self):
        from harness.rails.sql_guard import SqlGuard, SqlRejected
        g = SqlGuard({"t", "u"})
        for ok in ["SELECT extract(year FROM to_date(d, 'DD/MM/YYYY')) FROM t",
                   "SELECT 1 FROM t a, u b", "SELECT 1 FROM t JOIN LATERAL generate_series(1, 2) g ON true",
                   "WITH x AS (SELECT 1 FROM t) SELECT * FROM x, u"]:
            g.check(ok)
        for bad in ["SELECT 1 FROM t, secret", "SELECT * FROM (SELECT * FROM secret) s",
                    "SELECT 1 FROM t WHERE x IN (SELECT y FROM secret)", "SELECT pg_sleep(9)",
                    "DELETE FROM t", "SELECT 1; SELECT 2"]:
            with self.assertRaises(SqlRejected, msg=bad):
                g.check(bad)


class QuestionFileTests(unittest.TestCase):
    def test_twenty_questions_and_frozen_key_fits(self):
        from harness.sqlexam.questions import load_expected, load_questions
        qs = load_questions(ROOT)
        self.assertEqual(len(qs), 20)
        self.assertTrue(all(q.traps is not None and q.question and q.gold_sql for q in qs))
        exp = load_expected(ROOT, qs, need_db=False)       # raises if a gold_sql changed
        self.assertEqual(set(exp["answers"]), {q.id for q in qs})

    def test_exam_questions_stay_out_of_prompts_and_profiler(self):
        """Honesty rule: the exam never leaks into what the model is taught."""
        from harness.sqlexam.questions import load_questions
        from harness.sqlexam.runner import SYSTEM
        prof = (ROOT / "backend/harness/sql_profiler.py").read_text()
        tools = (ROOT / "backend/parts/tools/sql_tools.py").read_text()
        self.assertNotIn("sql_exam", prof)
        for q in load_questions(ROOT):
            self.assertNotIn(q.question[:40], SYSTEM + prof + tools)

    def test_shape(self):
        from harness.sql_profiler import shape_of
        self.assertEqual(shape_of("002318"), "999999")
        self.assertEqual(shape_of("14/03/2019"), "99/99/9999")


class SwitchAndLogTests(Env):
    def test_profiler_switch_changes_setup_id_only_when_on(self):
        import yaml
        from harness.setup import parse_setup
        d = yaml.safe_load((ROOT / "setups/stand-in-perfect.yaml").read_text())
        off = parse_setup(d)
        self.assertEqual(off.setup_id(), parse_setup({**d, "sql": {"profiler": False}}).setup_id())
        self.assertNotEqual(off.setup_id(), parse_setup({**d, "sql": {"profiler": True}}).setup_id())

    def test_old_run_log_is_migrated_for_sql_rows(self):
        from harness import runlog
        res = Path(os.environ["HARNESS_RESULTS"])
        res.mkdir(parents=True)
        con = sqlite3.connect(res / runlog.DB_NAME)
        old = runlog.SCHEMA.replace("CHECK (kind IN ('exam', 'sql', 'ask'))", "CHECK (kind IN ('exam', 'ask'))")
        con.executescript(old)
        con.execute("INSERT INTO setups (setup_id, label, name, first_used, last_used, index_fingerprint, "
                    + ", ".join(f'"{s}"' for s in runlog.SLOTS) + ", setup_json) VALUES ("
                    + ", ".join("?" * (7 + len(runlog.SLOTS))) + ")",
                    ["s-1", "S001", "x", "t", "t", "f", *["p"] * len(runlog.SLOTS), "{}"])
        con.execute("INSERT INTO answers VALUES ('r/GF01', 's-1', 'exam', 'GF01', 't', NULL, 'yes', 0, 0)")
        con.commit(); con.close()
        with runlog.connect(res) as con:
            con.execute("INSERT INTO answers VALUES ('q/SQ01', 's-1', 'sql', 'SQ01', 't', NULL, 'no', 0, 0)")
            kinds = sorted(r[0] for r in con.execute("SELECT kind FROM answers"))
        self.assertEqual(kinds, ["exam", "sql"])


@unittest.skipUnless(HAS_DB, "set HARNESS_PG_DSN and run `harness sql-exam load` to run these")
class DatabaseTests(Env):
    def test_stand_ins_score_20_and_0_and_log_side_by_side(self):
        code, out = self.cli("sql-exam", "run", str(ROOT / "setups/stand-in-perfect.yaml"))
        self.assertEqual(code, 0, out)
        self.assertIn("Right          20 of 20", out)
        code, out = self.cli("sql-exam", "run", str(ROOT / "setups/stand-in-empty.yaml"))
        self.assertIn("Right          0 of 20", out)
        code, out = self.cli("sql-exam", "run", str(ROOT / "setups/stand-in-perfect-profiler.yaml"))
        self.assertIn("Right          20 of 20", out)
        self.assertIn("profiler on", out)
        self.cli("exam", str(ROOT / "setups/stand-in-perfect.yaml"), "--only", "GF44")
        code, out = self.cli("log")
        self.assertIn("52-fact exam", out)
        self.assertIn("20/20 right", out)
        self.assertIn("0/20 right", out)
        code, out = self.cli("log", "rebuild")
        self.assertIn("60 SQL exam rows", out)

    def test_grader_catches_common_mistakes(self):
        from harness.sqlexam.compare import compare
        from harness.sqlexam.questions import load_expected, load_questions
        from harness.sqlexam.runner import guard, run_query
        qs = {q.id: q for q in load_questions(ROOT)}
        exp = load_expected(ROOT, list(qs.values()))
        def right(qid, sql):
            q = run_query(sql, guard())
            return q["ok"] and compare(q["rows"], exp["answers"][qid]["rows"], qs[qid].ordered).right
        self.assertTrue(right("SQ09", qs["SQ09"].gold_sql))
        self.assertFalse(right("SQ09", qs["SQ09"].gold_sql.replace("LEFT JOIN sync", "JOIN sync")))
        self.assertFalse(right("SQ11", qs["SQ11"].gold_sql.replace("count(DISTINCT id)", "count(*)")))
        self.assertFalse(right("SQ04", qs["SQ04"].gold_sql.replace("/ 100.0", "")))
        self.assertFalse(right("SQ07", qs["SQ07"].gold_sql.replace("lpad(brix_cust_no, 6, '0')", "brix_cust_no")))

    def test_database_role_is_read_only(self):
        from harness.sqlexam.questions import run_select
        with self.assertRaises(Exception):
            run_select("DELETE FROM billing_customers")      # no guard here: the role says no

    def test_profiler_finds_hidden_structure(self):
        from harness import sql_profiler
        from harness.sqlexam.db import SCHEMA, connect
        with connect() as con:
            notes = {n.table: n.text() for n in sql_profiler.profile_schema(con, SCHEMA)}
        self.assertIn("joins crm_accounts.brix_cust_no", notes["brix_customers"])
        self.assertIn("after removing leading zeros", notes["brix_customers"])
        self.assertIn("shape 99/99/9999", notes["kestrel_invoices"])
        self.assertIn("joins support_orgs.id", notes["support_tickets"])

    def test_ask_shows_the_sql_used(self):
        from harness.sqlexam.questions import load_questions
        q = load_questions(ROOT, ["SQ12"])[0].question
        code, out = self.cli("ask", str(ROOT / "setups/stand-in-perfect-sql.yaml"), q, "--no-rate")
        self.assertEqual(code, 0, out)
        self.assertIn("SQL used (1 query)", out)
        self.assertIn("# PLAN:", out)
        self.assertIn("kestrel_invoices", out)
        import json
        row = json.loads((Path(os.environ["HARNESS_RESULTS"]) / "real-use.jsonl").read_text().splitlines()[-1])
        self.assertEqual(row["queries"][0]["rows"], [[56]])
