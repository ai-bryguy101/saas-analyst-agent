"""Step 2, second part (ADR-0022, ADR-0023): log files become SQL rows,
typed columns, family and split-file views, and agent SQL on the analytics
tables (read-only role, table cards, finder, real-table exam).

    PYTHONPATH=backend python3 -m unittest discover -s backend/tests -v

The Postgres group needs HARNESS_PG_DSN; without it those tests are skipped."""
from __future__ import annotations

import json
import os
import sqlite3
import unittest

from harness.parse.readers.logs import read_log
from harness.rails.sql_guard import SqlGuard, SqlRejected

HAS_DB = bool(os.environ.get("HARNESS_PG_DSN"))

WEB = ('10.40.1.162 - - [01/Mar/2025:00:00:00 -0500] "GET /v2/sites/1 HTTP/1.1" 200 24101 "-" "ELB/2.0" 0.843\n'
       '10.40.1.228 - - [01/Mar/2025:00:00:24 -0500] "POST /v2/jobs HTTP/1.1" 503 12 "-" "curl/8" 2.5\n'
       '10.40.1.9 - - [02/Mar/2025:10:00:00 -0500] "GET /v2/sites/2 HTTP/1.1" 200 99 "-" "ELB/2.0" 0.1\n')
APP = ("# host=app01.dal.example.local\n"
       "2016-03-08 00:00:13,796 INFO  [exec-5] c.b.ops.web.Access - req=88101314 GET /api/v1/workorders 200 330ms\n"
       "2016-03-08 00:00:20,001 ERROR [exec-6] c.b.ops.Mailer - SMTP slow 811ms\n"
       "\tat c.b.ops.Mailer.send(Mailer.java:42)\n"
       "\tat c.b.ops.Mailer.run(Mailer.java:17)\n"
       + "".join(f"2016-03-08 00:01:{i:02d},301 INFO  [exec-6] c.b.ops.web.Access - req=8810{i:04d} "
                 f"GET /api/v1/workorders 404 41ms\n" for i in range(10))
       + "this line fits no pattern\n")
FW = ("Jun  1 00:01:08 fw01 kernel: [WAN_IN-3010-D]IN=eth0 OUT= SRC=198.51.100.52 DST=203.0.113.10 LEN=1488 PROTO=TCP SPT=8366 DPT=443\n"
      "Jun  1 00:02:12 fw01 kernel: [WAN_IN-2000-A]IN=eth0 OUT= SRC=198.51.100.30 DST=203.0.113.10 LEN=105 PROTO=UDP SPT=39498 DPT=53\n")


class LogReaderTests(unittest.TestCase):
    def test_web_access_rows_are_typed_and_keep_line_numbers(self):
        p = read_log(WEB, "web_logs/access-2025-03.log")
        t = p.tables[0]
        self.assertEqual((t.family, len(t.rows)), ("web_access", 3))
        row = dict(zip(t.columns, t.rows[1]))
        self.assertEqual((row["status"], row["method"], row["ts"]), ("503", "POST", "2025-03-01 00:00:24"))
        self.assertEqual(t.types["status"], "integer")
        self.assertEqual(t.lines, ["1", "2", "3"])
        cards = [b for b in p.blocks if b.kind == "table_summary"]
        self.assertEqual(len(cards), 2)                       # one card per day
        self.assertEqual(cards[0].fields["date"], "2025-03-01")

    def test_app_log_joins_stack_trace_and_keeps_unmatched_lines_as_text(self):
        p = read_log(APP, "app_logs/app-2016-03-08.app01.log")
        t = p.tables[0]
        self.assertEqual((t.family, len(t.rows)), ("app_log", 12))
        rows = [dict(zip(t.columns, r)) for r in t.rows]
        self.assertEqual(rows[0]["host"], "app01.dal.example.local")   # from the header line
        self.assertEqual((rows[0]["http_status"], rows[0]["req_id"]), ("200", "88101314"))
        self.assertIn("Mailer.java:17", rows[1]["message"])            # the trace joined its row
        self.assertEqual(t.lines[1], "3-5")                            # the row spans the trace
        self.assertIn("log_header", [b.kind for b in p.blocks])
        unmatched = [b for b in p.blocks if b.kind == "log" and "unmatched" in b.tags]
        self.assertEqual(len(unmatched), 1)
        self.assertIn("fits no pattern", unmatched[0].text)
        self.assertTrue(any("1 line(s) matched no" in n for n in p.notes))

    def test_syslog_reads_key_value_pairs_and_avoids_sql_words(self):
        p = read_log(FW, "it_ops/syslog/fw01_2022-06.log")
        t = p.tables[0]
        self.assertEqual(t.family, "syslog")
        for c in ("src", "dst", "proto", "dpt", "kv_in", "kv_out"):
            self.assertIn(c, t.columns)
        self.assertNotIn("in", t.columns)
        row = dict(zip(t.columns, t.rows[0]))
        self.assertEqual((row["tag"], row["dpt"]), ("WAN_IN-3010-D", "443"))
        self.assertTrue(row["ts"].startswith("2022-06-01"))           # year from the file name
        self.assertIn("year-from-file-name", t.tags)

    def test_text_that_is_no_log_family_is_left_alone(self):
        self.assertIsNone(read_log("hello\nworld\n", "notes.txt"))


class GuardQuotedNameTests(unittest.TestCase):
    def test_quoted_names_are_checked_like_plain_names(self):
        g = SqlGuard(allowed_tables={"log_web_access"})
        g.check('SELECT count(*) FROM "log_web_access"')
        with self.assertRaises(SqlRejected):
            g.check('SELECT * FROM "tables_index"')
        with self.assertRaises(SqlRejected):
            g.check('SELECT "pg_sleep"(5)')


class FinderTests(unittest.TestCase):
    def test_keyword_finder_picks_the_log_view_for_a_log_question(self):
        from harness.analytics import Finder, TableCard
        cards = [TableCard("log_web_access", "view", ["data/raw/web_logs/a/access-2025-01.log.gz"], "rows",
                           "web_access", 10, [["status", "integer", "status"], ["path", "text", "path"]]),
                 TableCard("t_invoices", "table", ["data/raw/billing/invoices.csv"], "rows", None, 5,
                           [["amount", "text", "amount"]]),
                 TableCard("t_audit", "table", ["data/raw/datalake/api_audit/audit_2025_03.binpb"], "AuditEvent",
                           None, 5, [["status", "text", "status"]])]
        f = Finder(cards)
        self.assertEqual(f.find("How many web requests returned status 503?", 1)[0].name, "log_web_access")
        self.assertEqual(f.find("invoice amounts", 1)[0].name, "t_invoices")

    def test_question_names_files_not_tables(self):
        from harness.analytics import TableCard
        from harness.sqlexam.realgen import describe_source
        v = TableCard("split_x", "view", [f"data/raw/u/usage_2023-0{i}.csv" for i in range(1, 4)], "rows",
                      None, 9, [])
        s = describe_source(v)
        self.assertIn("usage_2023-*.csv", s)
        self.assertNotIn("split_x", s)


class SetupIdTests(unittest.TestCase):
    def test_new_sql_fields_keep_old_setup_ids(self):
        from pathlib import Path
        from harness.setup import load_setup
        root = Path(__file__).resolve().parents[2] / "setups"
        old = {"pg-standin-bm25": "s-f9e76768", "pg-standin-hybrid": "s-74d2e181",
               "stand-in-perfect-sql": "s-311c5f53", "stand-in-perfect-profiler": "s-1da877d1"}
        for name, sid in old.items():
            self.assertEqual(load_setup(root / f"{name}.yaml").setup_id(), sid, name)
        a = load_setup(root / "pg-standin-analytics.yaml")
        self.assertEqual((a.sql.tables, a.sql.find_tables), ("analytics", 6))
        self.assertNotEqual(a.setup_id(), old["pg-standin-hybrid"])


@unittest.skipUnless(HAS_DB, "set HARNESS_PG_DSN (Postgres) to run these")
class AnalyticsDbTests(unittest.TestCase):
    SCHEMA = "tables_unittest2"

    def setUp(self):
        from harness.sqlexam.db import connect
        self.con = connect()
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE files (path TEXT, sha256 TEXT, reader TEXT, reader_version INT)")
        db.execute("CREATE TABLE tables_index (table_name TEXT, path TEXT, source_table TEXT, columns TEXT, "
                   "rows INT, types TEXT, family TEXT)")
        for i, m in enumerate(("01", "02")):
            path = f"logs/access-2025-{m}.log"
            db.execute("INSERT INTO files VALUES (?, ?, 'log', 2)", (path, f"sha{i}"))
            t = f"t_web_{m}"
            db.execute(f'CREATE TABLE "{t}" (source_file TEXT, source_line TEXT, status TEXT, ts TEXT, msg TEXT)')
            db.execute(f'INSERT INTO "{t}" VALUES (?, \'1\', \'200\', \'2025-{m}-01 10:00:00\', \'ok\')', (path,))
            db.execute(f'INSERT INTO "{t}" VALUES (?, \'2\', \'oops\', \'2025-{m}-02 10:00:00\', \'bad\')', (path,))
            db.execute("INSERT INTO tables_index VALUES (?, ?, 'rows', ?, 2, ?, 'web_access')",
                       (t, path, '["status","ts","msg"]', '["integer","timestamp","text"]'))
        for y in ("2021", "2022"):
            path = f"usage/usage_{y}.csv"
            db.execute("INSERT INTO files VALUES (?, ?, 'csv', 1)", (path, f"sha{y}"))
            t = f"t_usage_{y}"
            db.execute(f'CREATE TABLE "{t}" (source_file TEXT, source_line TEXT, tenant TEXT, seats TEXT)')
            db.execute(f'INSERT INTO "{t}" VALUES (?, \'2\', \'acme\', \'5\')', (path,))
            db.execute("INSERT INTO tables_index VALUES (?, ?, 'rows', ?, 1, NULL, NULL)",
                       (t, path, '["tenant","seats"]'))
        from harness.ingest import tables
        self.report = tables.load(self.con, db, self.SCHEMA, fresh=True, log=lambda m: None)

    def tearDown(self):
        self.con.execute(f"DROP SCHEMA IF EXISTS {self.SCHEMA} CASCADE")
        self.con.commit()
        self.con.close()

    def test_typed_columns_views_and_read_only_role(self):
        from harness import analytics as an
        r = self.report
        self.assertEqual(r["values_not_fitting_type"], 2)        # 'oops' twice: kept as NULL, counted
        self.assertIn("log_web_access", r["family_views"])
        self.assertIn("split_usage_usage_csv", r["family_views"])
        cols, rows, _ = an.run_select(self.SCHEMA, "SELECT count(*), count(status), max(ts) FROM log_web_access")
        self.assertEqual(rows, [[4, 2, "2025-02-02T10:00:00"]])
        cols, rows, _ = an.run_select(self.SCHEMA, "SELECT sum(seats::int) FROM split_usage_usage_csv")
        self.assertEqual(rows, [[10]])
        for bad in ("SELECT * FROM tables_index", "SELECT count(*) FROM pg_authid"):
            with self.assertRaises(Exception):
                an.run_select(self.SCHEMA, bad)
        with self.assertRaises(Exception):                       # READ ONLY even if the guard missed it
            an.run_select(self.SCHEMA, "CREATE TABLE x (a int)")
        allowed = an.allowed_names(self.con, self.SCHEMA)
        self.assertNotIn("tables_index", allowed)
        self.assertIn("log_web_access", allowed)

    def test_cards_collapse_views_and_finder_and_generator_run(self):
        from harness import analytics as an
        from harness.sqlexam import realgen
        cards = an.build_cards(self.con, self.SCHEMA)
        names = sorted(c.name for c in cards)
        self.assertEqual(names, ["log_web_access", "split_usage_usage_csv"])
        web = [c for c in cards if c.name == "log_web_access"][0]
        self.assertEqual((web.rows, len(web.files)), (4, 2))
        self.assertIn("2 files stacked", web.text())
        notes = an.profile_notes(self.SCHEMA, "test", ["log_web_access"],
                                 __import__("pathlib").Path(__import__("tempfile").mkdtemp()))
        self.assertEqual(notes[0].rows, 4)
        cards = [c for c in cards]
        for c in cards:
            c.rows = 100                                          # let the tiny tables pass the size bar
        qs = realgen.generate(self.con, self.SCHEMA, cards, log=lambda m: None)
        self.assertTrue(qs)
        for q in qs:
            self.assertNotIn(q["gold_table"], q["question"])     # questions name files, not tables
            SqlGuard(allowed_tables=an.allowed_names(self.con, self.SCHEMA)).check(q["gold_sql"])


if __name__ == "__main__":
    unittest.main()
