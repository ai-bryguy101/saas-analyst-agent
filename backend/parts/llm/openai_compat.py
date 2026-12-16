"""Answering model through an OpenAI-compatible chat API (O1: b, task H020).

Default: Llama 3.1 8B Instruct on DeepInfra, the main model (ADR-0014).
The same part works for any server that speaks the OpenAI chat format
(Ollama on a laptop, vLLM, other hosts): change base_url, model and
key_env in the setup file.

What it does on each call:
  1. Translates our Message list into OpenAI chat messages.
  2. Sends one POST to <base_url>/chat/completions. It waits and tries again
     on 429 (too many requests), 5xx and network errors.
  3. Translates the reply back into a ModelReply with token usage.

The spend meter (rails/spend.py) checks the budget before the call and
records the cost after it. This part adds one more guard of its own: it
refuses a prompt larger than max_prompt_tokens before sending anything.

The key comes from key_env (DEEPINFRA_API_KEY) in the environment or the
git-ignored .env file. It never appears in a log, an error or a run folder.

Small open models sometimes write a tool call as JSON text instead of using
the tool_calls field. With text_tool_calls on, such text is read as a call
when it names one of the offered tools.
"""
from __future__ import annotations

import json
import re
import time

from pydantic import BaseModel, ConfigDict, Field

from harness import net
from harness.registry import Part, register
from harness.types import Message, ModelReply, ToolCall, ToolSpec, Usage

STOP = {"stop": "end", "tool_calls": "tool_use", "function_call": "tool_use",
        "length": "max_tokens", "content_filter": "refusal"}

INVALID = "invalid_tool_call"     # a call whose arguments were not valid JSON


class PromptTooLong(RuntimeError):
    pass


class ProviderError(RuntimeError):
    pass


def to_wire(system: str, messages: list[Message], tools: list[ToolSpec]) -> tuple[list, list]:
    """Our messages and tool specs -> OpenAI chat `messages` and `tools`."""
    out: list[dict] = [{"role": "system", "content": system}] if system else []
    for m in messages:
        if m.role == "user":
            out.append({"role": "user", "content": m.text})
        elif m.role == "assistant":
            d: dict = {"role": "assistant", "content": m.text or None}
            if m.tool_calls:
                d["tool_calls"] = [{"id": c.id, "type": "function",
                                    "function": {"name": c.name, "arguments": json.dumps(c.args)}}
                                   for c in m.tool_calls]
            elif d["content"] is None:
                d["content"] = ""
            out.append(d)
        else:                                   # tool results: one message each
            for r in m.tool_results:
                content = r.content or "(empty)"
                if r.is_error and not content.lower().startswith("error"):
                    content = "Error: " + content
                out.append({"role": "tool", "tool_call_id": r.call_id, "content": content})
    wire_tools = [{"type": "function",
                   "function": {"name": t.name, "description": t.description,
                                "parameters": t.input_schema}} for t in tools]
    return out, wire_tools


def _parse_args(name: str, raw) -> tuple[str, dict]:
    if isinstance(raw, dict):
        return name, raw
    try:
        args = json.loads(raw or "{}")
    except (TypeError, ValueError):
        args = None
    if isinstance(args, dict):
        return name, args
    # Keep the bad call visible to the model: the tools answer "unknown
    # tool", so the model sees an error and can try again.
    return INVALID, {"tool": name, "arguments": str(raw)[:500]}


_FUNC_TAG = re.compile(r"<function=([\w.-]+)>\s*(\{.*?\})\s*</function>", re.S)


def text_tool_calls(text: str, tool_names: set[str], prefix: str) -> list[ToolCall]:
    """Read tool calls that a model wrote as text. Two common shapes:
    {"name": "search_docs", "parameters": {...}} (also a list of these, or
    after <|python_tag|>), and <function=search_docs>{...}</function>."""
    calls: list[ToolCall] = []
    for name, body in _FUNC_TAG.findall(text):
        if name in tool_names:
            n, args = _parse_args(name, body)
            calls.append(ToolCall(f"{prefix}{len(calls)}", n, args))
    if calls:
        return calls
    t = text.strip().replace("<|python_tag|>", "").strip()
    if t.startswith("```"):
        t = t.strip("`").removeprefix("json").strip()
    if not t.startswith(("{", "[")):
        return []
    try:
        obj = json.loads(t)
    except ValueError:
        return []
    for o in obj if isinstance(obj, list) else [obj]:
        if not isinstance(o, dict) or o.get("name") not in tool_names:
            return []                     # only all-or-nothing: plain JSON answers stay answers
        args = o.get("parameters", o.get("arguments", {}))
        n, a = _parse_args(o["name"], args)
        calls.append(ToolCall(f"{prefix}{len(calls)}", n, a))
    return calls


def from_wire(data: dict, model_id: str, tool_names: set[str], read_text_calls: bool,
              est_input: int, step: int) -> ModelReply:
    """OpenAI chat reply -> ModelReply."""
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    text = msg.get("content") or ""
    calls = []
    for i, c in enumerate(msg.get("tool_calls") or []):
        f = c.get("function") or {}
        name, args = _parse_args(f.get("name", ""), f.get("arguments"))
        calls.append(ToolCall(c.get("id") or f"call-{step}-{i}", name, args))
    stop = STOP.get(choice.get("finish_reason") or "stop", choice.get("finish_reason") or "end")
    if not calls and read_text_calls and tool_names and stop != "max_tokens":
        calls = text_tool_calls(text, tool_names, f"txt-{step}-")
        if calls:
            text = ""
    if stop == "max_tokens":
        calls = []                        # a cut-off call is not safe to run
    elif calls:
        stop = "tool_use"
    u = data.get("usage") or {}
    if u.get("prompt_tokens") is not None:
        usage = Usage(int(u["prompt_tokens"]), int(u.get("completion_tokens") or 0))
    else:                                  # no usage sent: count high so the meter never under-counts
        usage = Usage(est_input, net.rough_tokens(text, [[c.name, c.args] for c in calls]))
    return ModelReply(text, calls, usage, stop, model_id)


@register("llm", "openai_compat")
class OpenAICompat(Part):
    """Any OpenAI-compatible chat server. Default: Llama 3.1 8B on DeepInfra."""

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        provider: str = "deepinfra"            # first half of model_id, for the price row
        base_url: str = "https://api.deepinfra.com/v1/openai"
        model: str = "meta-llama/Meta-Llama-3.1-8B-Instruct"
        key_env: str | None = "DEEPINFRA_API_KEY"   # None for a local server with no key
        temperature: float = Field(0.0, ge=0, le=2)
        max_prompt_tokens: int = Field(120_000, gt=0)  # Llama 3.1: 131,072 in + out
        text_tool_calls: bool = True
        timeout_s: float = Field(120.0, gt=0)
        retries: int = Field(4, ge=0, le=10)

    post = staticmethod(net.post_json)      # tests swap this for a fake

    def __init__(self, settings=None):
        super().__init__(settings)
        self._key: str | None = None
        self._step = 0

    @property
    def model_id(self) -> str:
        return f"{self.s.provider}:{self.s.model}"

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.s.key_env:
            if self._key is None:
                self._key = net.api_key(self.s.key_env)
            h["Authorization"] = f"Bearer {self._key}"
        return h

    def complete(self, system, messages, tools, max_tokens) -> ModelReply:
        wire, wire_tools = to_wire(system, messages, tools)
        body: dict = {"model": self.s.model, "messages": wire, "max_tokens": max_tokens,
                      "temperature": self.s.temperature}
        if wire_tools:
            body["tools"] = wire_tools
            body["tool_choice"] = "auto"
        est = net.rough_tokens(wire, wire_tools)
        if est > self.s.max_prompt_tokens:
            raise PromptTooLong(f"prompt is about {est:,} tokens; this setup allows "
                                f"{self.s.max_prompt_tokens:,} (max_prompt_tokens). Nothing was sent.")
        url = self.s.base_url.rstrip("/") + "/chat/completions"
        headers = self._headers()
        wait, last = 2.0, ""
        for _ in range(self.s.retries + 1):
            try:
                status, data = self.post(url, body, headers, self.s.timeout_s)
            except OSError as e:               # timeout, refused, DNS
                status, data, last = 0, {}, f"network error: {type(e).__name__}"
            if status == 200:
                self._step += 1
                return from_wire(data, self.model_id, {t.name for t in tools},
                                 self.s.text_tool_calls, est, self._step)
            if status and status != 429 and status < 500:
                detail = data.get("error") or data.get("detail") or data
                raise ProviderError(net.redact(f"{self.s.provider} answered {status}: {detail}"[:800],
                                               self._key))
            last = last if not status else f"HTTP {status}"
            time.sleep(wait)
            wait = min(wait * 2, 60)
        raise ProviderError(f"{self.s.provider} kept failing ({last}) after "
                            f"{self.s.retries + 1} tries; try again later")
