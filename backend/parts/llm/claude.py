"""Answering model through the native Claude API (O1: b, task H020).

Default: Claude Haiku 5.5, the backup model (ADR-0014). Uses the official
`anthropic` Python package: pip install -e 'backend[claude]'.

What it does on each call:
  1. Translates our Message list into Claude API messages. All tool results
     of one turn go back in one user message, as the API requires.
  2. Sends one request. The SDK waits and tries again on 429 and 5xx.
  3. Translates the reply back into a ModelReply with token usage, cache
     reads and cache writes included.

Thinking: Haiku 5.5 thinks before it answers unless told not to. Its
reasoning comes back as thinking blocks that must be sent back unchanged on
the next call. The part keeps its own copy of each reply (ModelReply.raw)
and replays it, so nothing is lost or edited.

Price guard: Haiku 5.5 costs five times more when a prompt passes 100,000
tokens. The price row covers the cheaper rate only, so this part refuses a
prompt above max_prompt_tokens (90,000) before sending it.

Credentials: ANTHROPIC_API_KEY in the environment or the git-ignored .env
file, or a profile from `ant auth login`. The key never appears in a log,
an error or a run folder.
"""
from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from harness import net
from harness.registry import Part, register
from harness.types import Message, ModelReply, ToolCall, ToolSpec, Usage

STOP = {"end_turn": "end", "stop_sequence": "end", "pause_turn": "end",
        "tool_use": "tool_use", "max_tokens": "max_tokens",
        "model_context_window_exceeded": "max_tokens", "refusal": "refusal"}

RAW_KEY = "anthropic"


class PromptTooLong(RuntimeError):
    pass


class NoClaude(RuntimeError):
    pass


def _get(block, key, default=None):
    return block.get(key, default) if isinstance(block, dict) else getattr(block, key, default)


def _plain(block) -> dict:
    """One reply block as plain JSON data, every field kept (thinking
    signatures included), so it can be replayed exactly."""
    if isinstance(block, dict):
        return dict(block)
    return block.model_dump(mode="json", exclude_none=True)


def to_wire(messages: list[Message]) -> list[dict]:
    """Our messages -> Claude API messages. Turns with the same role next to
    each other are merged, because the API wants user and assistant to take
    turns."""
    out: list[dict] = []
    for m in messages:
        if m.role == "user":
            role, content = "user", [{"type": "text", "text": m.text or "(empty)"}]
        elif m.role == "assistant":
            role = "assistant"
            if m.raw and RAW_KEY in m.raw:
                content = [dict(b) for b in m.raw[RAW_KEY]]
            else:
                content = ([{"type": "text", "text": m.text}] if m.text else []) + [
                    {"type": "tool_use", "id": c.id, "name": c.name, "input": c.args}
                    for c in m.tool_calls]
                content = content or [{"type": "text", "text": "(no answer)"}]
        else:
            role, content = "user", [
                {"type": "tool_result", "tool_use_id": r.call_id,
                 "content": r.content or "(empty)", "is_error": r.is_error}
                for r in m.tool_results]
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(content)
        else:
            out.append({"role": role, "content": content})
    return out


def tools_to_wire(tools: list[ToolSpec]) -> list[dict]:
    return [{"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in tools]


def from_wire(resp, model_id: str) -> ModelReply:
    """Claude API reply -> ModelReply."""
    blocks = list(_get(resp, "content") or [])
    text = "".join(_get(b, "text", "") for b in blocks if _get(b, "type") == "text")
    calls = []
    for b in blocks:
        if _get(b, "type") == "tool_use":
            args = _get(b, "input") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {"_unparsed": args[:500]}
            calls.append(ToolCall(_get(b, "id"), _get(b, "name"), args))
    raw_stop = _get(resp, "stop_reason") or "end_turn"
    stop = STOP.get(raw_stop, raw_stop)
    if stop in ("max_tokens", "refusal"):
        calls = []                     # a cut-off or refused turn is not safe to act on
    u = _get(resp, "usage")
    usage = Usage(int(_get(u, "input_tokens") or 0), int(_get(u, "output_tokens") or 0),
                  int(_get(u, "cache_read_input_tokens") or 0),
                  int(_get(u, "cache_creation_input_tokens") or 0))
    return ModelReply(text, calls, usage, stop, model_id,
                      raw={RAW_KEY: [_plain(b) for b in blocks]})


@register("llm", "claude")
class Claude(Part):
    """Claude through the official SDK. Default: Haiku 5.5."""

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        model: str = "claude-haiku-5-5"
        effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"   # API default for Haiku 5.5
        thinking: Literal["adaptive", "off"] = "adaptive"
        cache: bool = True                    # cache the repeated start of each prompt
        max_prompt_tokens: int = Field(90_000, gt=0)
        timeout_s: float = Field(120.0, gt=0)
        retries: int = Field(4, ge=0, le=10)

        @model_validator(mode="after")
        def _off_needs_low_effort(self):
            if self.thinking == "off" and self.effort in ("xhigh", "max"):
                raise ValueError("thinking: off works only with effort low, medium or high")
            return self

    def __init__(self, settings=None):
        super().__init__(settings)
        self.client = None                    # tests set a fake client here

    @property
    def model_id(self) -> str:
        return self.s.model

    def _client(self):
        if self.client is None:
            try:
                import anthropic
            except ImportError as e:
                raise NoClaude("the anthropic package is not installed: "
                               "pip install -e 'backend[claude]'") from e
            try:
                key = net.api_key("ANTHROPIC_API_KEY")
            except net.MissingKey:
                key = None                    # fall back to an `ant auth login` profile
            kw = {"max_retries": self.s.retries, "timeout": self.s.timeout_s}
            try:
                self.client = anthropic.Anthropic(api_key=key, **kw) if key else anthropic.Anthropic(**kw)
            except Exception as e:
                raise NoClaude("no Claude API credentials: put ANTHROPIC_API_KEY=... in the "
                               "repo's .env (git-ignored) or run `ant auth login`") from e
        return self.client

    def request(self, system, messages, tools, max_tokens) -> dict:
        req: dict = {"model": self.s.model, "max_tokens": max_tokens,
                     "messages": to_wire(messages),
                     "output_config": {"effort": self.s.effort},
                     "thinking": {"type": "disabled" if self.s.thinking == "off" else "adaptive"}}
        if system:
            req["system"] = system
        if tools:
            req["tools"] = tools_to_wire(tools)
        if self.s.cache:
            req["cache_control"] = {"type": "ephemeral"}
        return req

    def complete(self, system, messages, tools, max_tokens) -> ModelReply:
        req = self.request(system, messages, tools, max_tokens)
        est = net.rough_tokens(req.get("system", ""), req["messages"], req.get("tools", []))
        if est > self.s.max_prompt_tokens:
            raise PromptTooLong(f"prompt is about {est:,} tokens; this setup allows "
                                f"{self.s.max_prompt_tokens:,} (max_prompt_tokens). Nothing was sent.")
        client = self._client()
        try:
            resp = client.messages.create(**req)
        except Exception as e:
            name = type(e).__name__
            if "Authentication" in name or "PermissionDenied" in name:
                raise NoClaude("Claude refused the credentials: check ANTHROPIC_API_KEY in .env "
                               "or run `ant auth login`") from None
            raise
        return from_wire(resp, self.model_id)
