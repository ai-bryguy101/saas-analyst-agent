"""LangGraph as the agent loop (H023, ADR-0018). The same job as tool_loop,
drawn as a graph: a `model` node, a `tools` node and two routing edges.

Fair-test rule: only the *loop* comes from LangGraph. The model socket,
tools, prompt pack, spend gate, trace rail, SQL guard and citation rail are
ours, exactly as tool_loop uses them. No LangChain chat model, no ToolNode,
no prebuilt agent, so LangGraph adds no prompt text of its own.

LangGraph is optional: the harness runs without it, and this part only
imports it when a setup picks `loop: langgraph`.
"""
from __future__ import annotations

import operator
import uuid
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from pydantic import BaseModel, ConfigDict, Field

from harness.registry import Part, register
from harness.rails.spend import BudgetExceeded, UnknownPrice
from harness.types import LoopResult, Message, Usage
from parts.loop.loops import _call

try:                    # optional: only setups with `loop: langgraph` need it
    from langgraph.runtime import Runtime
except ImportError:     # pragma: no cover - depends on the machine
    Runtime = Any

RAN_OUT = "I ran out of steps before I could answer."


class LoopState(TypedDict):
    """What flows along the graph's edges. `Annotated[..., operator.add]` is a
    reducer: a node returns only its new items and LangGraph appends them."""
    messages: Annotated[list[Message], operator.add]
    fetched: Annotated[list[str], operator.add]
    path: Annotated[list[str], operator.add]     # node names in visit order, for the trace
    usage: Usage
    steps: int                                   # model calls so far
    stop_reason: str


@dataclass
class RunContext:
    """Per-question things a node needs that must not live in the state
    (they are not data and cannot be saved by a checkpointer)."""
    ctx: Any            # harness LoopContext
    system: str
    specs: list
    max_steps: int


def _no_retry(e: Exception) -> bool:
    # Never retry a refusal from our own rails: a budget stop is final.
    return not isinstance(e, (BudgetExceeded, UnknownPrice))


@register("loop", "langgraph")
class LangGraphLoop(Part):
    """LangGraph StateGraph loop: model node, tools node, conditional edges.
    Same steps and limits as tool_loop; optional retries and checkpoints."""

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        retries: int = Field(0, ge=0, le=5)    # extra tries for a failed model call (0 = like tool_loop)
        checkpoint: bool = False               # save the state after every node (in memory)

    def __init__(self, settings=None):
        super().__init__(settings)
        self._graph = None
        self._saver = None

    # -- building the graph (once per part, reused for every question) ------
    def _build(self):
        try:
            from langgraph.graph import END, START, StateGraph
            from langgraph.types import RetryPolicy
        except ImportError as e:      # pragma: no cover - depends on the machine
            raise RuntimeError("loop 'langgraph' needs the langgraph package: "
                               "pip install -e 'backend[langgraph]'") from e

        def model_node(state: LoopState, runtime: Runtime[RunContext]) -> dict:
            rc = runtime.context
            reply = _call(rc.ctx, rc.system, state["messages"], rc.specs)
            return {"messages": [Message("assistant", reply.text, reply.tool_calls, raw=reply.raw)],
                    "usage": state["usage"] + reply.usage,
                    "steps": state["steps"] + 1,
                    "stop_reason": reply.stop_reason,
                    "path": ["model"]}

        def tools_node(state: LoopState, runtime: Runtime[RunContext]) -> dict:
            rc = runtime.context
            calls = state["messages"][-1].tool_calls
            results = [rc.ctx.tools.run(c, rc.ctx.tool_ctx) for c in calls]
            return {"messages": [Message("tool", tool_results=results)],
                    "fetched": [i for r in results for i in r.passage_ids],
                    "path": ["tools"]}

        def after_model(state: LoopState) -> str:
            return "tools" if state["messages"][-1].tool_calls else END

        def after_tools(state: LoopState, runtime: Runtime[RunContext]) -> str:
            return "model" if state["steps"] < runtime.context.max_steps else END

        g = StateGraph(LoopState, context_schema=RunContext)
        retry = (RetryPolicy(max_attempts=1 + self.s.retries, retry_on=_no_retry)
                 if self.s.retries else None)
        g.add_node("model", model_node, retry_policy=retry)
        g.add_node("tools", tools_node)
        g.add_edge(START, "model")
        g.add_conditional_edges("model", after_model, ["tools", END])
        g.add_conditional_edges("tools", after_tools, ["model", END])
        if self.s.checkpoint:
            from langgraph.checkpoint.memory import InMemorySaver
            from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
            # A checkpoint is a saved copy of the state. Name our own data
            # shapes as safe to load back; anything else stays blocked.
            ours = [("harness.types", n) for n in ("Message", "ToolCall", "ToolResult", "Usage")]
            self._saver = InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=ours))
        return g.compile(checkpointer=self._saver)

    def graph(self):
        if self._graph is None:
            self._graph = self._build()
        return self._graph

    # -- the slot interface ---------------------------------------------------
    def run(self, question, ctx):
        specs = ctx.tools.specs(ctx.tool_ctx)
        rc = RunContext(ctx=ctx, system=ctx.prompts.system([s.name for s in specs]),
                        specs=specs, max_steps=ctx.max_steps)
        start: LoopState = {"messages": [Message("user", question)], "fetched": [],
                            "path": [], "usage": Usage(), "steps": 0, "stop_reason": ""}
        # Each model call is two graph "super-steps" (model + tools); leave room
        # so our own max_steps, not LangGraph's recursion limit, ends the run.
        graph = self.graph()             # build first: it creates the checkpointer
        config: dict = {"recursion_limit": 2 * ctx.max_steps + 5}
        if self._saver is not None:
            config["configurable"] = {"thread_id": uuid.uuid4().hex}
        final = graph.invoke(start, config=config, context=rc)

        detail = {"path": final["path"]}
        if self._saver is not None:
            detail["checkpoints"] = sum(1 for _ in graph.get_state_history(config))
        ctx.trace.add("graph", "loop", **detail)

        last = final["messages"][-1]
        model_id = ctx.model.model_id
        if last.role == "tool":          # tools ran last: we hit max_steps
            return LoopResult(RAN_OUT, set(final["fetched"]), final["usage"],
                              final["steps"], model_id, "max_steps")
        return LoopResult(last.text, set(final["fetched"]), final["usage"],
                          final["steps"], model_id, final["stop_reason"])
