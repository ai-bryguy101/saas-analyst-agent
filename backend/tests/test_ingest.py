"""Step 2: chunk router, chunkers, retrievers, voyage embedder, Postgres store
(spec 004, ADR-0020, ADR-0021).

    PYTHONPATH=backend python3 -m unittest discover -s backend/tests -v

The first groups need nothing. The last group needs Postgres with pgvector
and pg_search and HARNESS_PG_DSN set; without it those tests are skipped."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from harness.registry import build, load_all
from harness.types import Hit, Passage

load_all()
TOK = build("tokenizer", "whitespace", {})
HAS_DB = bool(os.environ.get("HARNESS_PG_DSN"))


def blk(seq, kind, text, locator=None, **fields):
    return {"seq": seq, "kind": kind, "text": text, "locator": locator or f"block {seq}",
            "fields": fields, "tags": []}


class SplitTests(unittest.TestCase):
    def test_short_text_is_one_piece(self):
        from parts.chunker.blocks import split_lines
        self.assertEqual(split_lines("a b\nc", TOK, 10, 2), [(0, 1, "a b\nc")])

    def test_cuts_at_line_edges_within_limit_with_overlap(self):
        from parts.chunker.blocks import split_lines
        text = "\n".join(f"w{i} x y z" for i in range(20))        # 4 tokens a line, 80 in all
        parts = split_lines(text, TOK, 20, 8)
        self.assertTrue(all(TOK.count(t) <= 20 for _, _, t in parts))
        self.assertEqual(parts[0][:2], (0, 4))
        self.assertEqual(parts[1][0], 3)                          # two lines (8 tokens) repeated
        self.assertEqual(parts[-1][1], 19)                        # nothing lost at the end

    def test_one_very_long_line_is_cut_by_tokens(self):
        from parts.chunker.blocks import split_lines
        parts = split_lines(" ".join(f"t{i}" for i in range(50)), TOK, 20, 5)
        self.assertTrue(all(TOK.count(t) <= 20 for _, _, t in parts))
        self.assertIn("t49", parts[-1][2])

    def test_sub_locator_keeps_real_line_numbers(self):
        from parts.chunker.blocks import sub_locator
        self.assertEqual(sub_locator("lines 101-200", 0, 24, 100), "lines 101-125")
        self.assertEqual(sub_locator("message 3", 10, 19, 40), "message 3 (lines 11-20 of 40)")


class ChunkerTests(unittest.TestCase):
    def test_message_chunker_one_per_message_and_long_ones_keep_subject(self):
        c = build("chunker", "message", {"max_tokens": 30, "overlap": 0})
        long = "\n".join(f"line {i} of the body text" for i in range(30))
        ps = c.chunk_blocks("m.mbox", [blk(0, "message", "short one", subject="Hi"),
                                       blk(1, "message", long, subject="Renewal", **{"from": "a@x.example"})],
                            TOK, {})
        self.assertEqual(ps[0].text, "short one")
        self.assertTrue(len(ps) > 2)
        self.assertTrue(all(p.text.startswith("subject: Renewal") for p in ps[2:]))
        self.assertEqual(len({p.id for p in ps}), len(ps))

    def test_time_window_breaks_on_a_quiet_gap(self):
        c = build("chunker", "time_window", {"gap_minutes": 60})
        ps = c.chunk_blocks("s.json", [blk(0, "message", "a", ts="1561987500"),
                                       blk(1, "message", "b", ts="1561987600"),
                                       blk(2, "message", "c", ts="1561999999")], TOK, {})
        self.assertEqual([p.meta["seqs"] for p in ps], [[0, 1], [2]])

    def test_turns_pack_without_cutting_a_turn_and_carry_the_title(self):
        c = build("chunker", "turn", {"max_tokens": 12})
        turns = [blk(i, "turn", f"Speaker {i}: one two three") for i in range(6)]
        ps = c.chunk_blocks("call.json", turns, TOK, {"title": "Acme discovery"})
        self.assertTrue(all(p.text.startswith("[Acme discovery]") for p in ps))
        self.assertEqual(sorted(s for p in ps for s in p.meta["seqs"]), list(range(6)))


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.r = build("chunker", "router", {})

    def test_picks_by_kind_and_fields(self):
        self.assertEqual(self.r.pick(blk(0, "message", "x", subject="s")), "message")
        self.assertEqual(self.r.pick(blk(0, "message", "x", ts="1")), "time_window")
        self.assertEqual(self.r.pick(blk(0, "message", "x", control_id="1")), "record_card")
        self.assertEqual(self.r.pick(blk(0, "turn", "x")), "turn")
        self.assertEqual(self.r.pick(blk(0, "record", "x")), "record_card")
        self.assertEqual(self.r.pick(blk(0, "page", "x")), "page")
        self.assertEqual(self.r.pick(blk(0, "brand_new_kind", "x")), "fallback_window")

    def test_rules_come_from_the_setup(self):
        r = build("chunker", "router", {"rules": [{"kinds": ["record"], "chunker": "fallback_window"}]})
        self.assertEqual(r.pick(blk(0, "record", "x")), "fallback_window")

    def test_every_block_lands_in_a_passage_and_ids_are_unique(self):
        blocks = [blk(0, "title", "Policy", title="Policy"), blk(1, "section", "intro " * 700, heading="A"),
                  blk(2, "section", "short", heading="B"), blk(3, "record", "id: 1"),
                  blk(4, "log", "\n".join(f"l{i} a b c" for i in range(300)), "lines 1-300"),
                  blk(5, "odd", "something")]
        ps = self.r.chunk_blocks("f.txt", blocks, TOK)
        self.assertEqual({s for p in ps for s in p.meta["seqs"]}, set(range(6)))
        self.assertEqual(len({p.id for p in ps}), len(ps))
        self.assertTrue(all(p.meta["tokens"] <= 500 + 5 for p in ps))   # +5: the title line on top
        self.assertEqual({p.meta["chunker"] for p in ps},
                         {"section", "record_card", "time_window", "fallback_window"})
        logs = [p for p in ps if p.meta["chunker"] == "time_window"]
        self.assertEqual(logs[0].locator, "lines 1-125")

    def test_unknown_chunker_name_fails_at_setup_time(self):
        with self.assertRaises(LookupError):
            build("chunker", "router", {"rules": [{"kinds": ["x"], "chunker": "nope"}]})


class RetrieverTests(unittest.TestCase):
    def test_rrf_merges_by_rank(self):
        from parts.retriever.simple import rrf
        P = lambda i: Passage(i, "f", "l", i)                                       # noqa: E731
        a = [Hit(P("x"), 9, "kw"), Hit(P("y"), 8, "kw")]
        b = [Hit(P("y"), 0.9, "vec"), Hit(P("z"), 0.8, "vec")]
        got = rrf([a, b], 3)
        self.assertEqual(got[0].passage.id, "y")                # in both lists
        self.assertEqual({h.passage.id for h in got}, {"x", "y", "z"})

    def test_new_retrievers_run_on_the_memory_store(self):
        store, emb = build("store", "memory", {}), build("embedder", "hashed_words", {})
        ps = [Passage("a", "f", "l", "invoice 75052 double billed"), Passage("b", "f", "l", "sync failures")]
        store.add(ps, emb.embed([p.text for p in ps]))
        for name in ("bm25", "fulltext", "hybrid"):
            hits = build("retriever", name, {}).retrieve("invoice 75052", store, emb, 2)
            self.assertEqual(hits[0].passage.id, "a", name)


class VoyageTests(unittest.TestCase):
    def make(self, answers, **settings):
        from parts.embedder import voyage
        from harness.rails.spend import SpendMeter, load_prices
        v = build("embedder", "voyage", settings)
        v._key = "test-key"
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        v.spend = SpendMeter(load_prices(), ledger=Path(tmp.name) / "spend-ledger.csv")   # never the real ledger
        calls = []

        def fake(url, body, headers, timeout):
            calls.append(body)
            status = answers.pop(0) if answers else 200
            if status != 200:
                return status, {"detail": "slow down"}
            return 200, {"data": [{"index": i, "embedding": [float(len(t))] * 2} for i, t in enumerate(body["input"])],
                         "usage": {"total_tokens": 10 * len(body["input"])}}
        v.post = staticmethod(fake)
        voyage.time.sleep = lambda s: None
        return v, calls

    def test_batches_keep_order_and_count_tokens(self):
        v, calls = self.make([], batch_texts=2)
        out = v.embed(["a", "bb", "ccc"], "query")
        self.assertEqual([o[0] for o in out], [1.0, 2.0, 3.0])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["input_type"], "query")
        self.assertEqual(calls[0]["output_dimension"], 1024)
        self.assertEqual(v.used_tokens, 30)

    def test_retries_on_429_and_stops_on_400(self):
        v, calls = self.make([429, 200])
        self.assertEqual(len(v.embed(["x"])), 1)
        v2, _ = self.make([400])
        with self.assertRaises(RuntimeError):
            v2.embed(["x"])

    def test_cap_stops_before_sending(self):
        from parts.embedder.voyage import TokenCap
        v, calls = self.make([], cap_tokens=1)
        with self.assertRaises(TokenCap):
            v.embed(["many words here"])
        self.assertEqual(calls, [])


class TableNameTests(unittest.TestCase):
    def test_long_names_fit_postgres_and_stay_unique(self):
        from harness.ingest.tables import PG_MAX, pg_name
        seen: set[str] = set()
        long = "t_" + "x" * 80
        a, b = pg_name(long + "a", seen), pg_name(long + "b", seen)
        self.assertNotEqual(a, b)
        self.assertTrue(len(a.encode()) <= PG_MAX and len(b.encode()) <= PG_MAX)
        c = pg_name("Amount", seen)
        self.assertNotEqual(pg_name("amount", seen), c)


@unittest.skipUnless(HAS_DB, "set HARNESS_PG_DSN (Postgres with pgvector and pg_search) to run these")
class PostgresTests(unittest.TestCase):
    def setUp(self):
        self.s = build("store", "postgres", {})
        self.s.open("x/unittest0000")
        self.emb = build("embedder", "hashed_words", {"dims": 16})
        self.s.begin(16, fresh=True)
        ps = [Passage("f1#b0", "f1", "line 1", "Invoice 75052 was double billed", {"chunker": "record_card", "seqs": [0]}),
              Passage("f1#b1", "f1", "line 2", "sync failures cause churn", {"chunker": "record_card", "seqs": [1]}),
              Passage("f2#b0", "f2", "page 1", "the cat sat on the mat", {"chunker": "page", "seqs": [0]})]
        self.s.add(ps, self.emb.embed([p.text for p in ps]))
        self.s.file_done("f1", 2)
        self.s.commit()
        self.s.build_indexes(log=lambda m: None)
        self.s.finish()

    def tearDown(self):
        self.s.con.execute("DROP SCHEMA IF EXISTS ix_unittest0000 CASCADE")
        self.s.con.commit()

    def test_both_keyword_methods_and_vector_search(self):
        self.assertTrue(self.s.open("x/unittest0000"))
        self.assertEqual(self.s.keyword_search("75052 invoice", 2, method="bm25")[0].passage.id, "f1#b0")
        self.assertEqual(self.s.keyword_search("churn failures", 2, method="builtin")[0].passage.id, "f1#b1")
        v = self.emb.embed(["the cat sat on the mat"], "query")[0]
        self.assertEqual(self.s.vector_search(v, 1)[0].passage.id, "f2#b0")
        self.assertEqual([p.id for p in self.s.find_by_source("f1")], ["f1#b0", "f1#b1"])
        self.assertEqual(self.s.get("f2#b0").meta["chunker"], "page")
        self.assertEqual(self.s.keyword_search("   ", 2), [])

    def test_resume_knows_loaded_files(self):
        self.assertEqual(self.s.begin(16), {"f1"})
        self.assertEqual(self.s.count(), 3)

    def test_tables_load_with_long_names(self):
        import sqlite3
        from harness.ingest import tables
        db = sqlite3.connect(":memory:")
        long_t = "t_" + "a" * 70
        db.execute("CREATE TABLE tables_index (table_name TEXT, path TEXT, source_table TEXT, columns TEXT, rows INT)")
        db.execute("CREATE TABLE files (path TEXT, sha256 TEXT)")
        db.execute("INSERT INTO files VALUES ('f.csv', 'x')")
        db.execute(f'CREATE TABLE "{long_t}" (source_file TEXT, source_line TEXT, "{"c" * 90}" TEXT)')
        db.execute(f'INSERT INTO "{long_t}" VALUES (\'f.csv\', \'2\', \'v\')')
        db.execute("INSERT INTO tables_index VALUES (?, 'f.csv', 'rows', ?, 1)", (long_t, f'["{"c" * 90}"]'))
        r = tables.load(self.s.con, db, "tables_unittest", fresh=True, log=lambda m: None)
        self.assertEqual((r["tables"], r["rows"]), (1, 1))
        self.s.con.execute("DROP SCHEMA tables_unittest CASCADE")
        self.s.con.commit()


if __name__ == "__main__":
    unittest.main()
