"""Embedding and image-reading spend in the monthly ledger (ADR-0025).

Every paid call checks its worst case against the monthly cap before it is
sent, and writes one ledger line after it. No test here makes a real call:
Voyage answers through a fake post, and the image reader through a fake paid
client. No keys are needed."""
from __future__ import annotations

import csv
import datetime as dt
import io
import os
import re
import tempfile
import unittest
from pathlib import Path

import yaml

from harness.rails.spend import BudgetExceeded, SpendMeter, attach_spend, load_prices
from harness.registry import build
from harness.types import Usage

ROOT = Path(__file__).resolve().parents[2]
HAIKU = "claude-haiku-5-5"


def _png(size=(200, 120)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("L", size, 255).save(buf, "PNG")
    return buf.getvalue()


def write_ledger(path: Path, usd: float, what: str = "exam/ask") -> None:
    """A ledger that already holds `usd` of spend this month."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "model_id", "usd", "what"])
        w.writerow([dt.datetime.now().isoformat(timespec="seconds"), "m", f"{usd:.6f}", what])


def ledger_rows(path: Path) -> list[dict]:
    with path.open() as f:
        return list(csv.DictReader(f))


def voyage(tokens_per_call: int = 10):
    """The real voyage part with a fake HTTP post. Returns (part, calls)."""
    from parts.embedder import voyage as mod
    v = build("embedder", "voyage", {})
    v._key = "test-key"
    calls = []

    def fake(url, body, headers, timeout):
        calls.append(body)
        return 200, {"data": [{"index": i, "embedding": [1.0] * 4} for i in range(len(body["input"]))],
                     "usage": {"total_tokens": tokens_per_call}}
    v.post = staticmethod(fake)
    mod.time.sleep = lambda s: None
    return v, calls


class PaidFakeClient:
    """Answers like HaikuClient: a priced model, a worst case and real usage."""
    label = "test reader (stand-in)"
    model = HAIKU

    def __init__(self, usage=(1500, 300)):
        self.usage, self.calls = usage, 0

    def worst_case(self, png):
        from harness.parse.vision import PROMPT_TOKENS, image_tokens_upper
        return self.model, image_tokens_upper(png) + PROMPT_TOKENS, 4000

    def read(self, png, path, page):
        self.calls += 1
        return {"text": "INVOICE 4471", "description": "A receipt.", "reader": self.label,
                "cost_usd": 0.0, "usage": {"input_tokens": self.usage[0], "output_tokens": self.usage[1]}}


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Path(self.tmp.name) / "spend-ledger.csv"

    def tearDown(self):
        self.tmp.cleanup()

    def meter(self, prices=None, run_cap=0.0, cap=10.0, ledger=True):
        return SpendMeter(prices or load_prices(), run_cap_usd=run_cap, monthly_cap_usd=cap,
                          ledger=self.ledger if ledger else None)


class MeterTests(Tmp):
    PRICES = {"m": {"input": 1.0, "output": 0.0}}

    def test_monthly_check_counts_this_runs_lines_once(self):
        # $4 written by this run. Before the fix the check added it twice
        # (ledger + run total), so a $5 call looked like $13 and was refused.
        s = self.meter(self.PRICES, run_cap=100.0)
        s.record("m", Usage(4_000_000, 0), "exam/ask")
        s.check("m", 5_000_000, 0)                       # $4 + $5 = $9: allowed
        with self.assertRaises(BudgetExceeded):
            s.check("m", 7_000_000, 0)                   # $4 + $7 = $11: refused

    def test_spend_with_no_ledger_still_counts(self):
        s = self.meter(self.PRICES, run_cap=100.0, ledger=False)
        s.record("m", Usage(6_000_000, 0))
        with self.assertRaises(BudgetExceeded):
            s.check("m", 5_000_000, 0)

    def test_run_budget_is_for_the_model_only(self):
        # --budget gates answer-model calls. Embedding and image calls have their
        # own run limits (cap_tokens, --cap) and are held by the monthly cap.
        s = self.meter(self.PRICES, run_cap=0.0)
        s.check("m", 1_000_000, 0, kind="embed")         # $1: allowed with no run budget
        with self.assertRaises(BudgetExceeded):
            s.check("m", 1_000_000, 0)                   # same call as "llm": refused

    def test_kinds_are_tallied_and_named_in_the_ledger(self):
        s = self.meter(self.PRICES, run_cap=100.0)
        s.record("m", Usage(1_000_000, 0), "exam/ask")
        s.record("m", Usage(2_000_000, 0), "embed/document", kind="embed")
        s.record("m", Usage(3_000_000, 0), kind="vision")
        self.assertEqual(s.spent_by_kind, {"llm": 1.0, "embed": 2.0, "vision": 3.0})
        self.assertEqual(s.spent_run, 1.0)               # Frame.ask still reports model cost only
        self.assertEqual([r["what"] for r in ledger_rows(self.ledger)],
                         ["exam/ask", "embed/document", "vision"])

    def test_attach_spend_reaches_only_parts_that_pay(self):
        v, _ = voyage()
        parser = build("parser", "own_readers", {})
        free = build("embedder", "hashed_words", {})
        m = self.meter()
        attach_spend([v, parser, free, None], m)
        self.assertIs(v.spend, m)
        self.assertIs(parser.spend, m)
        self.assertFalse(hasattr(free, "spend"))


class EmbedTests(Tmp):
    def test_every_batch_writes_a_ledger_line(self):
        v, calls = voyage(tokens_per_call=500_000)
        v.spend = self.meter()
        v.s.batch_texts = 2
        v.embed(["a", "bb", "ccc"])
        rows = ledger_rows(self.ledger)
        self.assertEqual(len(calls), 2)
        self.assertEqual([(r["model_id"], r["what"]) for r in rows], [("voyage-4", "embed/document")] * 2)
        self.assertEqual([float(r["usd"]) for r in rows], [0.03, 0.03])     # 500K tokens x $0.06/M
        self.assertAlmostEqual(v.spend.spent_by_kind["embed"], 0.06)

    def test_monthly_cap_stops_embedding_before_sending(self):
        write_ledger(self.ledger, 10.0)                   # the month is already at the $10 cap
        v, calls = voyage()
        v.spend = self.meter()
        with self.assertRaises(BudgetExceeded) as e:
            v.embed(["many words here"])
        self.assertIn("monthly cap", str(e.exception))
        self.assertEqual(calls, [])                       # nothing sent
        with self.assertRaises(BudgetExceeded):           # asked again: still refused, still nothing sent
            v.embed(["many words here"])
        self.assertEqual(calls, [])
        self.assertEqual(len(ledger_rows(self.ledger)), 1)

    def test_embed_spend_counts_toward_the_cap_for_other_calls(self):
        # $9.99 of model spend, then a $0.012 embedding batch passes the cap.
        write_ledger(self.ledger, 9.99)
        v, calls = voyage(tokens_per_call=200_000)
        m = self.meter(run_cap=1.0)
        v.spend = m
        v.embed(["first batch"])                          # worst case is tiny: allowed
        self.assertEqual(len(calls), 1)
        with self.assertRaises(BudgetExceeded):           # the next embed batch is refused
            v.embed(["second batch"])
        with self.assertRaises(BudgetExceeded):           # and so is an image read or a model call
            m.check(HAIKU, 1000, 100, kind="vision")
        self.assertEqual(len(calls), 1)

    def test_budget_stop_is_not_retried(self):
        # The stop is raised before _call, so the 429/5xx retry loop never sees it.
        write_ledger(self.ledger, 10.0)
        v, calls = voyage()
        v.spend = self.meter()
        tries = []
        v._call = lambda items, kind: tries.append(items)
        with self.assertRaises(BudgetExceeded):
            v.embed(["x"])
        self.assertEqual(tries, [])

    def test_worst_case_is_never_below_the_word_estimate(self):
        from parts.embedder.voyage import Voyage
        for t in ["", "a b c d e f", "x" * 1000, "1234-5678-9012"]:
            self.assertGreaterEqual(Voyage.worst_tokens(t), Voyage.estimate(t))
        self.assertGreaterEqual(Voyage.worst_tokens("x" * 1000), 500)


class VisionTests(Tmp):
    def test_paid_reads_write_ledger_lines_and_cache_hits_do_not(self):
        from harness.parse.vision import ImageReader, VisionCache
        client = PaidFakeClient(usage=(1500, 300))
        ir = ImageReader(client, VisionCache(Path(self.tmp.name) / "vc.sqlite"), spend=self.meter())
        out = ir.read_page(_png(), "a.png", 1, 1)
        want = (1500 * 0.10 + 300 * 0.50) / 1e6           # Haiku row in prices.yaml
        self.assertAlmostEqual(out.cost_usd, want, places=12)
        ir.read_page(_png(), "a.png", 1, 1)               # same image: from cache, free
        rows = ledger_rows(self.ledger)
        self.assertEqual(client.calls, 1)
        self.assertEqual(ir.cache_hits, 1)
        self.assertEqual([(r["model_id"], r["what"]) for r in rows], [(HAIKU, "vision/page")])
        self.assertAlmostEqual(float(rows[0]["usd"]), want, places=6)

    def test_monthly_cap_stops_image_reads_before_the_call(self):
        from harness.parse.vision import ImageReader
        write_ledger(self.ledger, 9.999)                  # $0.001 left; one page's worst case is more
        client = PaidFakeClient()
        ir = ImageReader(client, spend=self.meter())
        first = ir.read_page(_png(), "a.png", 1, 2)
        second = ir.read_page(_png((50, 50)), "a.png", 2, 2)
        self.assertEqual(client.calls, 0)                 # never called, never retried
        self.assertEqual([b.kind for b in first.blocks + second.blocks], ["page_unread", "page_unread"])
        self.assertIn("monthly", ir.stopped)
        self.assertEqual(len(ledger_rows(self.ledger)), 1)

    def test_image_worst_case_reads_the_png_size(self):
        from harness.parse.vision import UNKNOWN_IMAGE_TOKENS, image_tokens_upper, png_size
        self.assertEqual(png_size(_png((1500, 750))), (1500, 750))
        self.assertEqual(image_tokens_upper(_png((1500, 750))), 1500)
        self.assertEqual(image_tokens_upper(b"not a png"), UNKNOWN_IMAGE_TOKENS)

    def test_stand_in_reader_costs_nothing_and_writes_nothing(self):
        from harness.parse.vision import ImageReader, StandInClient
        path = ROOT / "data/exam/vision_standin.json"
        if not path.exists():
            raise unittest.SkipTest("stand-in results missing")
        ir = ImageReader(StandInClient(path), spend=self.meter())
        ir.read_page(b"", "data/raw/fax_server/inbound/FAX_20200706_103315_TRICOPW.tif", 1, 1)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(ir.spend.spent_by_kind, {})

    def test_every_paid_price_has_a_dated_source(self):
        for model_id, row in load_prices().items():
            free = row["input"] == 0 and row["output"] == 0
            if not free:
                self.assertRegex(row.get("source", ""), r"checked \d{4}-\d{2}-\d{2}", model_id)
        self.assertIn("voyage-4", load_prices())


class RunTests(unittest.TestCase):
    """One question through the frame. Embedding, image reading and the model
    share one meter, so all three land in the same ledger."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HARNESS_RESULTS"] = str(Path(self.tmp.name) / "results")
        os.environ["HARNESS_INDEXES"] = str(Path(self.tmp.name) / "indexes")
        self.ledger = Path(os.environ["HARNESS_RESULTS"]) / "spend-ledger.csv"

    def tearDown(self):
        os.environ.pop("HARNESS_RESULTS", None)
        os.environ.pop("HARNESS_INDEXES", None)
        os.environ.pop("DEEPINFRA_API_KEY", None)
        self.tmp.cleanup()

    def frame(self, budget: float):
        """trails-llama with the voyage embedder in place of hashed_words."""
        from harness.frame import Frame
        from harness.setup import parse_setup
        data = yaml.safe_load((ROOT / "setups/trails-llama.yaml").read_text())
        data["parts"]["embedder"] = "voyage"
        meter = SpendMeter(load_prices(), run_cap_usd=budget, ledger=self.ledger)
        f = Frame(parse_setup(data, "test"), spend=meter)
        v = f.parts["embedder"]
        self.assertIs(v.spend, meter)                     # the frame gave its meter to the embedder
        v._key = "test-key"
        self.embed_calls = []

        def fake(url, body, headers, timeout):
            self.embed_calls.append(body["input_type"])
            return 200, {"data": [{"index": i, "embedding": [1.0] * 1024} for i in range(len(body["input"]))],
                         "usage": {"total_tokens": 1000 * len(body["input"])}}
        v.post = staticmethod(fake)
        return f

    def test_one_run_writes_model_embedding_and_image_lines(self):
        from harness.parse.vision import ImageReader
        f = self.frame(budget=0.05)
        f.ensure_index(log=lambda *_: None)
        self.assertIn("document", self.embed_calls)

        def post(url, body, headers, timeout):
            if body["messages"][-1]["role"] == "user":
                return 200, {"choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                    "role": "assistant", "content": None, "tool_calls": [{
                        "id": "c1", "type": "function",
                        "function": {"name": "search_docs", "arguments": '{"query": "churn"}'}}]}}],
                    "usage": {"prompt_tokens": 3000, "completion_tokens": 40}}
            pid = re.search(r"^id: (.+)$", body["messages"][-1]["content"], re.M).group(1)
            return 200, {"choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": f"Sync failures drive churn [cite:{pid}]."}}],
                "usage": {"prompt_tokens": 4000, "completion_tokens": 60}}
        f.parts["llm"].post = staticmethod(post)
        os.environ["DEEPINFRA_API_KEY"] = "sk-test"
        a, _ = f.ask("Why do customers churn?")
        ImageReader(PaidFakeClient(), spend=f.spend).read_page(_png(), "scan.png", 1, 1)

        rows = ledger_rows(self.ledger)
        kinds = {r["what"].split("/")[0] for r in rows}
        self.assertTrue({"embed", "exam", "vision"} <= kinds, kinds)
        self.assertAlmostEqual(a.cost_usd, (7000 * 0.03 + 100 * 0.05) / 1e6, places=9)   # model cost only
        total = sum(float(r["usd"]) for r in rows)
        self.assertAlmostEqual(f.spend.month_spent(), total, places=9)
        self.assertAlmostEqual(sum(f.spend.spent_by_kind.values()), total, places=5)

    def test_full_month_stops_index_embedding_before_any_call(self):
        write_ledger(self.ledger, 10.0, "embed/document")
        f = self.frame(budget=0.05)
        with self.assertRaises(BudgetExceeded):
            f.ensure_index(log=lambda *_: None)
        self.assertEqual(self.embed_calls, [])


if __name__ == "__main__":
    unittest.main()
