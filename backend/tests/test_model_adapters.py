"""Model adapter tests (task H020, ADR-0024). Run from the repo root:
    PYTHONPATH=backend python3 -m unittest backend.tests.test_model_adapters -v
Everything here is free: every reply is a fake. No network, no key, and the
anthropic package is not needed (the Claude part takes a fake client)."""
from __future__ import annotations

import io
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

from harness.types import Message, ToolCall, ToolResult, ToolSpec

ROOT = Path(__file__).resolve().parents[2]


class Env(unittest.TestCase):
    """Results and indexes go to a temporary folder (as in test_harness)."""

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

SEARCH = ToolSpec("search_docs", "Search.", {"type": "object", "properties": {"query": {"type": "string"}}})
OPEN = ToolSpec("open_doc", "Open.", {"type": "object", "properties": {"path": {"type": "string"}}})


def oa_reply(content=None, calls=None, finish="stop", usage=(100, 20)):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": i, "type": "function",
                              "function": {"name": n, "arguments": a}} for i, n, a in calls]
    out = {"choices": [{"index": 0, "message": msg, "finish_reason": finish}]}
    if usage:
        out["usage"] = {"prompt_tokens": usage[0], "completion_tokens": usage[1]}
    return out


class FakePost:
    """Stands in for harness.net.post_json: returns the queued answers in order."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, url, body, headers, timeout):
        self.calls.append({"url": url, "body": json.loads(json.dumps(body)), "headers": headers})
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def llama(post=None, **settings):
    from harness import registry
    m = registry.build("llm", "openai_compat", settings)
    if post is not None:
        m.post = post
    return m


class KeyEnv(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("DEEPINFRA_API_KEY")
        os.environ["DEEPINFRA_API_KEY"] = "sk-test-SECRET"
        import parts.llm.openai_compat as oc
        self._sleep = oc.time.sleep
        oc.time.sleep = lambda s: None

    def tearDown(self):
        import parts.llm.openai_compat as oc
        oc.time.sleep = self._sleep
        if self._old is None:
            os.environ.pop("DEEPINFRA_API_KEY", None)
        else:
            os.environ["DEEPINFRA_API_KEY"] = self._old


class OpenAICompatTranslation(unittest.TestCase):
    def test_messages_go_out_in_openai_shape(self):
        from parts.llm.openai_compat import to_wire
        msgs = [Message("user", "Why do customers churn?"),
                Message("assistant", "", [ToolCall("c1", "search_docs", {"query": "churn"})]),
                Message("tool", tool_results=[ToolResult("c1", "id: a#1\nchurn text", ["a#1"]),
                                              ToolResult("c2", "No file indexed at x.", [], True)])]
        wire, tools = to_wire("Be brief.", msgs, [SEARCH])
        self.assertEqual(wire[0], {"role": "system", "content": "Be brief."})
        self.assertEqual(wire[2]["tool_calls"][0]["function"],
                         {"name": "search_docs", "arguments": '{"query": "churn"}'})
        self.assertIsNone(wire[2]["content"])
        self.assertEqual([w["role"] for w in wire], ["system", "user", "assistant", "tool", "tool"])
        self.assertEqual(wire[3]["tool_call_id"], "c1")
        self.assertTrue(wire[4]["content"].startswith("Error: "))       # the model sees the failure
        self.assertEqual(tools[0], {"type": "function", "function": {
            "name": "search_docs", "description": "Search.", "parameters": SEARCH.input_schema}})

    def test_reply_comes_back_as_tool_calls_and_usage(self):
        from parts.llm.openai_compat import from_wire
        r = from_wire(oa_reply(None, [("c1", "search_docs", '{"query": "churn"}')], "tool_calls"),
                      "deepinfra:m", {"search_docs"}, True, 999, 1)
        self.assertEqual((r.stop_reason, r.tool_calls[0].args, r.usage.input_tokens, r.usage.output_tokens),
                         ("tool_use", {"query": "churn"}, 100, 20))

    def test_bad_arguments_become_a_visible_error(self):
        from parts.llm.openai_compat import INVALID, from_wire
        r = from_wire(oa_reply(None, [("c1", "search_docs", '{"query": churn')], "tool_calls"),
                      "deepinfra:m", {"search_docs"}, True, 0, 1)
        self.assertEqual(r.tool_calls[0].name, INVALID)          # tools answer "Unknown tool"
        self.assertEqual(r.tool_calls[0].args["tool"], "search_docs")

    def test_tool_calls_written_as_text_are_read(self):
        from parts.llm.openai_compat import from_wire
        names = {"search_docs", "open_doc"}
        for text in ['{"name": "search_docs", "parameters": {"query": "churn"}}',
                     '<|python_tag|>{"name": "search_docs", "arguments": {"query": "churn"}}',
                     '<function=search_docs>{"query": "churn"}</function>']:
            r = from_wire(oa_reply(text), "deepinfra:m", names, True, 0, 3)
            self.assertEqual([(c.name, c.args) for c in r.tool_calls], [("search_docs", {"query": "churn"})], text)
            self.assertEqual((r.stop_reason, r.text), ("tool_use", ""))
        # An answer that merely is JSON, or names no offered tool, stays an answer.
        for text in ['{"name": "Acme", "arr": 5}', '{"name": "delete_db", "parameters": {}}']:
            r = from_wire(oa_reply(text), "deepinfra:m", names, True, 0, 3)
            self.assertEqual((r.tool_calls, r.text), ([], text))
        r = from_wire(oa_reply('{"name": "search_docs", "parameters": {}}'), "deepinfra:m", names, False, 0, 3)
        self.assertEqual(r.tool_calls, [])                       # switched off

    def test_cut_off_reply_runs_no_tools(self):
        from parts.llm.openai_compat import from_wire
        r = from_wire(oa_reply("partial", [("c1", "search_docs", '{"query": "x"}')], "length"),
                      "deepinfra:m", {"search_docs"}, True, 0, 1)
        self.assertEqual((r.stop_reason, r.tool_calls), ("max_tokens", []))

    def test_missing_usage_is_counted_high_not_as_zero(self):
        from parts.llm.openai_compat import from_wire
        r = from_wire(oa_reply("An answer.", usage=None), "deepinfra:m", set(), True, 500, 1)
        self.assertEqual(r.usage.input_tokens, 500)
        self.assertGreater(r.usage.output_tokens, 0)


class OpenAICompatCalls(KeyEnv):
    def test_one_call_sends_model_tools_and_key(self):
        post = FakePost((200, oa_reply("Done.")))
        r = llama(post).complete("sys", [Message("user", "q")], [SEARCH], 300)
        c = post.calls[0]
        self.assertEqual(c["url"], "https://api.deepinfra.com/v1/openai/chat/completions")
        self.assertEqual((c["body"]["model"], c["body"]["max_tokens"], c["body"]["tool_choice"]),
                         ("meta-llama/Meta-Llama-3.1-8B-Instruct", 300, "auto"))
        self.assertEqual(c["headers"]["Authorization"], "Bearer sk-test-SECRET")
        self.assertEqual((r.text, r.model_id), ("Done.", "deepinfra:meta-llama/Meta-Llama-3.1-8B-Instruct"))

    def test_waits_and_retries_on_429_5xx_and_network_errors(self):
        post = FakePost((429, {}), TimeoutError("slow"), (503, {}), (200, oa_reply("Done.")))
        self.assertEqual(llama(post).complete("s", [Message("user", "q")], [], 100).text, "Done.")
        self.assertEqual(len(post.calls), 4)
        from parts.llm.openai_compat import ProviderError
        post = FakePost(*[(500, {})] * 3)
        with self.assertRaisesRegex(ProviderError, "3 tries"):
            llama(post, retries=2).complete("s", [Message("user", "q")], [], 100)

    def test_errors_never_show_the_key(self):
        from parts.llm.openai_compat import ProviderError
        post = FakePost((401, {"error": "bad token sk-test-SECRET"}))
        with self.assertRaises(ProviderError) as e:
            llama(post).complete("s", [Message("user", "q")], [], 100)
        self.assertNotIn("SECRET", str(e.exception))
        self.assertEqual(len(post.calls), 1)                    # 4xx is not retried

    def test_missing_key_is_a_clear_message(self):
        from harness.net import MissingKey
        os.environ.pop("DEEPINFRA_API_KEY")
        m = llama(FakePost(), key_env="HARNESS_TEST_NO_SUCH_KEY")
        with self.assertRaisesRegex(MissingKey, "HARNESS_TEST_NO_SUCH_KEY=... in the repo's .env"):
            m.complete("s", [Message("user", "q")], [], 100)

    def test_too_long_prompt_sends_nothing(self):
        from parts.llm.openai_compat import PromptTooLong
        post = FakePost()
        with self.assertRaises(PromptTooLong):
            llama(post, max_prompt_tokens=50).complete("s", [Message("user", "word " * 200)], [], 100)
        self.assertEqual(post.calls, [])


# -- Claude -----------------------------------------------------------------

def c_reply(blocks, stop="end_turn", usage=(100, 20, 0, 0)):
    return {"content": blocks, "stop_reason": stop,
            "usage": {"input_tokens": usage[0], "output_tokens": usage[1],
                      "cache_read_input_tokens": usage[2], "cache_creation_input_tokens": usage[3]}}


class FakeClaude:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **req):
        self.requests.append(json.loads(json.dumps(req)))
        return self.replies.pop(0)


def haiku(client=None, **settings):
    from harness import registry
    m = registry.build("llm", "claude", settings)
    m.client = client
    return m


THINK = {"type": "thinking", "thinking": "", "signature": "sig-abc"}


class ClaudeTranslation(unittest.TestCase):
    def test_tool_results_share_one_user_message(self):
        from parts.llm.claude import to_wire
        wire = to_wire([Message("user", "q"),
                        Message("assistant", "", [ToolCall("t1", "search_docs", {"query": "a"}),
                                                  ToolCall("t2", "open_doc", {"path": "b"})]),
                        Message("tool", tool_results=[ToolResult("t1", "A"), ToolResult("t2", "", [], True)])])
        self.assertEqual([w["role"] for w in wire], ["user", "assistant", "user"])
        self.assertEqual([b["tool_use_id"] for b in wire[2]["content"]], ["t1", "t2"])
        self.assertEqual(wire[2]["content"][1], {"type": "tool_result", "tool_use_id": "t2",
                                                 "content": "(empty)", "is_error": True})

    def test_reply_maps_stop_usage_and_keeps_raw_blocks(self):
        from parts.llm.claude import from_wire
        r = from_wire(c_reply([THINK, {"type": "text", "text": "Looking."},
                               {"type": "tool_use", "id": "t1", "name": "search_docs", "input": {"query": "x"}}],
                              "tool_use", (50, 30, 400, 10)), "claude-haiku-5-5")
        self.assertEqual((r.stop_reason, r.text, r.tool_calls[0].args), ("tool_use", "Looking.", {"query": "x"}))
        self.assertEqual((r.usage.input_tokens, r.usage.output_tokens, r.usage.cache_read_tokens,
                          r.usage.cache_write_tokens), (50, 30, 400, 10))
        self.assertEqual(r.raw["anthropic"][0], THINK)

    def test_refusal_and_cut_off_run_no_tools(self):
        from parts.llm.claude import from_wire
        call = {"type": "tool_use", "id": "t1", "name": "search_docs", "input": {}}
        for stop, ours in [("refusal", "refusal"), ("max_tokens", "max_tokens")]:
            r = from_wire(c_reply([call], stop), "claude-haiku-5-5")
            self.assertEqual((r.stop_reason, r.tool_calls), (ours, []))

    def test_works_with_sdk_objects_too(self):
        try:
            from anthropic.types import Message as SdkMessage
        except ImportError:
            self.skipTest("anthropic not installed")
        from parts.llm.claude import from_wire
        resp = SdkMessage.model_validate({
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
            "content": [THINK, {"type": "tool_use", "id": "t1", "name": "search_docs", "input": {"query": "x"}}],
            "stop_reason": "tool_use", "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5}})
        r = from_wire(resp, "claude-haiku-5-5")
        self.assertEqual((r.tool_calls[0].name, r.raw["anthropic"][0]), ("search_docs", THINK))


class ClaudeCalls(unittest.TestCase):
    def test_request_has_thinking_effort_cache_and_tools(self):
        fake = FakeClaude(c_reply([{"type": "text", "text": "Hi."}]))
        haiku(fake, effort="low").complete("sys", [Message("user", "q")], [SEARCH], 4000)
        req = fake.requests[0]
        self.assertEqual((req["model"], req["max_tokens"], req["system"]), ("claude-haiku-5-5", 4000, "sys"))
        self.assertEqual(req["thinking"], {"type": "adaptive"})
        self.assertEqual(req["output_config"], {"effort": "low"})
        self.assertEqual(req["cache_control"], {"type": "ephemeral"})
        self.assertEqual(req["tools"][0]["input_schema"], SEARCH.input_schema)
        haiku(fake := FakeClaude(c_reply([])), thinking="off", cache=False).complete("s", [Message("user", "q")], [], 10)
        self.assertEqual(fake.requests[0]["thinking"], {"type": "disabled"})
        self.assertNotIn("cache_control", fake.requests[0])
        self.assertNotIn("tools", fake.requests[0])

    def test_thinking_off_needs_effort_high_or_lower(self):
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):
            haiku(thinking="off", effort="max")

    def test_too_long_prompt_sends_nothing(self):
        from parts.llm.claude import PromptTooLong
        fake = FakeClaude()
        with self.assertRaises(PromptTooLong):
            haiku(fake, max_prompt_tokens=50).complete("s", [Message("user", "word " * 200)], [], 10)
        self.assertEqual(fake.requests, [])


# -- End to end through the frame, the loop and the spend meter ---------------

def _first_passage(tool_text: str) -> str:
    return re.search(r"^id: (.+)$", tool_text, re.M).group(1)


class FrameTests(Env):
    """A whole question through Frame.ask: loop, tools, citation rail, trace
    and spend meter, with each adapter answering from fake replies."""

    def frame(self, setup: str, budget: float):
        from harness.frame import Frame
        from harness.rails.spend import SpendMeter, load_prices
        from harness.setup import load_setup
        self.ledger = Path(os.environ["HARNESS_RESULTS"]) / "spend-ledger.csv"
        meter = SpendMeter(load_prices(), run_cap_usd=budget, ledger=self.ledger)
        f = Frame(load_setup(ROOT / f"setups/{setup}.yaml"), spend=meter)
        f.ensure_index(log=lambda *_: None)
        return f

    def test_llama_answers_with_a_tool_call_and_logs_cost(self):
        f = self.frame("trails-llama", budget=0.05)
        model = f.parts["llm"]

        def post(url, body, headers, timeout):
            if body["messages"][-1]["role"] == "user":
                return 200, oa_reply(None, [("c1", "search_docs", '{"query": "churn sync failures"}')],
                                     "tool_calls", (3000, 40))
            pid = _first_passage(body["messages"][-1]["content"])
            return 200, oa_reply(f"Sync failures drive churn [cite:{pid}].", usage=(4000, 60))
        model.post = staticmethod(post)
        os.environ["DEEPINFRA_API_KEY"] = "sk-test"
        try:
            a, trace = f.ask("Why do customers churn?")
        finally:
            os.environ.pop("DEEPINFRA_API_KEY", None)
        self.assertEqual((a.steps, a.stop_reason, a.tool_calls, len(a.citations)), (2, "end", 1, 1))
        want = (7000 * 0.03 + 100 * 0.05) / 1e6
        self.assertAlmostEqual(a.cost_usd, want, places=9)
        self.assertIn("deepinfra:meta-llama/Meta-Llama-3.1-8B-Instruct", self.ledger.read_text())
        model_steps = [s for s in trace.steps if s["kind"] == "model"]
        self.assertEqual([s["usage"]["input_tokens"] for s in model_steps], [3000, 4000])
        self.assertEqual(model_steps[0]["tool_calls"], ["search_docs"])

    def test_paid_model_with_no_budget_stops_before_any_call(self):
        from harness.rails.spend import BudgetExceeded
        f = self.frame("trails-llama", budget=0.0)
        post = FakePost()
        f.parts["llm"].post = post
        with self.assertRaises(BudgetExceeded):
            f.ask("Why do customers churn?")
        self.assertEqual(post.calls, [])
        self.assertFalse(self.ledger.exists())

    def test_haiku_replays_its_thinking_unchanged(self):
        f = self.frame("trails-haiku", budget=0.05)
        holder = {}

        def create(**req):
            holder.setdefault("reqs", []).append(json.loads(json.dumps(req)))
            last = req["messages"][-1]["content"]
            if last[0]["type"] == "text":
                return c_reply([THINK, {"type": "tool_use", "id": "t1", "name": "search_docs",
                                        "input": {"query": "churn sync failures"}}], "tool_use", (3000, 300, 0, 2500))
            pid = _first_passage(last[0]["content"])
            return c_reply([{"type": "text", "text": f"Sync failures drive churn [cite:{pid}]."}],
                           usage=(600, 200, 2500, 0))
        f.parts["llm"].client = SimpleNamespace(messages=SimpleNamespace(create=create))
        a, _ = f.ask("Why do customers churn?")
        self.assertEqual((a.steps, a.stop_reason, len(a.citations)), (2, "end", 1))
        second = holder["reqs"][1]["messages"]
        self.assertEqual(second[1]["content"][0], THINK)              # sent back exactly as received
        want = (3600 * 0.10 + 500 * 0.50 + 2500 * 0.01 + 2500 * 0.125) / 1e6
        self.assertAlmostEqual(a.cost_usd, want, places=9)

    def test_haiku_thinking_survives_the_langgraph_loop_with_checkpoints(self):
        try:
            import langgraph  # noqa: F401
        except ImportError:
            self.skipTest("langgraph not installed (pip install -e 'backend[langgraph]')")
        f = self.frame("trails-haiku", budget=0.05)
        from harness import registry
        f.setup.parts["loop"].part = "langgraph"
        f.setup.parts["loop"].settings = {"checkpoint": True}
        f.parts["loop"] = registry.build("loop", "langgraph", {"checkpoint": True})
        fake = FakeClaude(
            c_reply([THINK, {"type": "tool_use", "id": "t1", "name": "search_docs",
                             "input": {"query": "churn"}}], "tool_use"),
            c_reply([{"type": "text", "text": "No answer in the passages."}]))
        f.parts["llm"].client = fake
        a, _ = f.ask("Why do customers churn?")
        self.assertEqual((a.steps, a.stop_reason), (2, "end"))
        self.assertEqual(fake.requests[1]["messages"][1]["content"][0], THINK)

    def test_cli_shows_the_estimate_and_refuses_without_budget(self):
        code, out = self.cli("ask", str(ROOT / "setups/trails-llama.yaml"), "Why do customers churn?")
        self.assertEqual(code, 2)
        self.assertIn("Estimated cost", out)
        self.assertIn("--budget 0.01", out)


class PriceRowTests(unittest.TestCase):
    def test_every_real_setup_has_a_dated_price_row(self):
        from harness import registry
        from harness.rails.spend import load_prices
        from harness.setup import load_setup
        prices = load_prices()
        for name in ["trails-llama", "trails-haiku", "pg-voyage-hybrid-llama", "pg-voyage-hybrid-haiku"]:
            s = load_setup(ROOT / f"setups/{name}.yaml")
            c = s.parts["llm"]
            mid = registry.build("llm", c.part, c.settings).model_id
            self.assertIn(mid, prices, name)
            self.assertRegex(prices[mid]["source"], r"https://.+checked 2026-\d\d-\d\d", name)


if __name__ == "__main__":
    unittest.main()
