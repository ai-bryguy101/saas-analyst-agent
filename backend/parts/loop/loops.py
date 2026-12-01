"""Agent loops. tool_loop is our own loop (D2); one_shot is the cheapest
baseline. A LangGraph loop can join later as a framework plug-in (H023)."""
from __future__ import annotations

from harness.registry import Part, register
from harness.types import LoopResult, Message, Usage


def _approx_tokens(system: str, messages: list[Message]) -> int:
    chars = len(system) + sum(len(m.text) + sum(len(r.content) for r in m.tool_results)
                              for m in messages)
    return chars // 4 + 1


def _call(ctx, system, messages, tools):
    model = ctx.model
    ctx.spend.check(model.model_id, _approx_tokens(system, messages), ctx.max_tokens)
    reply = model.complete(system, messages, tools, ctx.max_tokens)
    cost = ctx.spend.record(model.model_id, reply.usage, "exam/ask")
    ctx.trace.add("model", "llm", model=model.model_id, stop=reply.stop_reason,
                  tool_calls=[c.name for c in reply.tool_calls],
                  usage=reply.usage.__dict__, cost_usd=round(cost, 6))
    return reply


@register("loop", "tool_loop")
class ToolLoop(Part):
    """Ask the model, run the tools it asks for, feed results back, repeat
    until it answers or hits max_steps."""

    def run(self, question, ctx):
        specs = ctx.tools.specs(ctx.tool_ctx)
        system = ctx.prompts.system([s.name for s in specs])
        messages = [Message("user", question)]
        usage, fetched = Usage(), set()
        for step in range(1, ctx.max_steps + 1):
            reply = _call(ctx, system, messages, specs)
            usage = usage + reply.usage
            messages.append(Message("assistant", reply.text, reply.tool_calls))
            if not reply.tool_calls:
                return LoopResult(reply.text, fetched, usage, step, reply.model_id, reply.stop_reason)
            results = [ctx.tools.run(c, ctx.tool_ctx) for c in reply.tool_calls]
            for r in results:
                fetched.update(r.passage_ids)
            messages.append(Message("tool", tool_results=results))
        return LoopResult("I ran out of steps before I could answer.", fetched, usage,
                          ctx.max_steps, ctx.model.model_id, "max_steps")


@register("loop", "one_shot")
class OneShot(Part):
    """Search once with the question, give the model the passages, one call.
    No tools for the model."""

    def run(self, question, ctx):
        t = ctx.tool_ctx
        hits = t.reranker.rerank(question, t.retriever.retrieve(question, t.store, t.embedder,
                                                                t.search_k * 3), t.search_k)
        ids = {h.passage.id for h in hits}
        ctx.trace.add("retrieve", "retriever", hits=[h.passage.id for h in hits])
        passages = "\n\n".join(f"id: {h.passage.id}\nsource: {h.passage.source_file}\n{h.passage.text[:1500]}"
                               for h in hits)
        system = ctx.prompts.system([])
        messages = [Message("user", f"{question}\n\nPassages:\n{passages}")]
        reply = _call(ctx, system, messages, [])
        return LoopResult(reply.text, ids, reply.usage, 1, reply.model_id, reply.stop_reason)
