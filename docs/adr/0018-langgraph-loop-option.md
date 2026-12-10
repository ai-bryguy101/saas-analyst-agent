# ADR-0018: LangGraph as a second agent loop, measured on the same exam

- Status: Accepted (the ask); the details marked "my pick" wait on Bryan
- Date: 2026-12-10
- Decider: Bryan

## Context
ADR-0012 keeps our own frame, with framework parts allowed inside a slot.

> Bryan, 2026-12-01: "both I want to do it from scratch but I want to see what
> parts the frameworks would have made easier how they work and how I could
> have used them to see the trade-offs"

> Bryan, 2026-12-10: "Add LangGraph option"

The agent loop (slot 10) is the part LangGraph is built for, so it is the
first framework part (task H023).

## Decision
- New part `loop: langgraph` in `backend/parts/loop/langgraph_loop.py`.
- Fair test (my pick): only the loop comes from LangGraph. The model socket,
  tools, prompt pack, spend gate, trace rail, SQL guard and citation rail are
  ours, the same objects `tool_loop` uses. No LangChain chat model, no
  `ToolNode`, no prebuilt agent. So the model sees exactly the same text.
- The graph: `START -> model -> (tool calls?) -> tools -> (steps left?) ->
  model ... -> END`. It keeps `tool_loop`'s rules: at most `max_steps` model
  calls, and the same "I ran out of steps" answer when it hits the limit.
- Two settings, both off by default so the first comparison is like for like:
  - `retries: N` gives the model node N extra tries, with backoff. A budget
    stop from the spend gate is never retried.
  - `checkpoint: true` saves the state after every node, in memory.
- The trace gets one extra step, `graph`, with the nodes in visit order and,
  with checkpoints on, how many were saved.
- LangGraph is optional: `pip install -e 'backend[langgraph]'`. The harness
  runs without it; only this part imports it.
- Setup `setups/stand-in-perfect-langgraph.yaml` differs from
  `stand-in-perfect` only in the loop line. It got its own ID: S004
  (`s-e755277e`).

## Results with the free stand-in (2026-12-10, langgraph 1.3.2)
| | tool_loop (S002) | langgraph (S004) |
|---|---|---|
| 52-fact exam | 39 right, 13 to mark | 39 right, 13 to mark |
| Same answer text, citations, steps, tool calls | | 52 of 52 |
| Loop time per question, median | 0.09 ms | 1.2 ms |
| First question (builds the graph) | 11 ms | 57 ms |
| With checkpoints on | | 4.4 ms |

The answers match word for word, so your marks on S002's 13 written answers
carry over to S004 (marks follow the answer text). The real comparison needs
Llama, where retries and step behaviour can differ.

The SQL exam (ADR-0016) calls the model directly, not through the loop slot.
So it scores the same for every loop and cannot compare them.

## What LangGraph made easier
1. **Retries:** one setting. Our loop has none; adding them by hand is a
   wrapper with a counter, a wait and a list of errors worth retrying.
2. **Checkpoints:** one setting saves the state after each node (5 per
   question here). This is the base for pause, resume and "a person approves
   this step" (LangGraph `interrupt`). A Postgres checkpointer exists, which
   fits our database. We have none of this in `tool_loop`.
3. **Streaming:** `graph.stream()` gives each node's output as it finishes.
   The website could show "searching... running SQL..." live. Not wired yet.
4. **New branches:** a new step, such as "check the SQL plan" or "ask a
   person", is one node and one edge. In our loop it is new code inside the
   `for` loop.
5. **A picture of the flow:** the graph has named nodes, and the path is in
   the trace (`model, tools, model`).

## What LangGraph got in the way of
1. **More code for the same job:** about 4 times the lines of `tool_loop`
   (state type, reducers, two routing functions, build step).
2. **Two step limits:** LangGraph counts "super-steps" (each node is one), not
   model calls. We set its `recursion_limit` to `2 x max_steps + 5` so our
   limit, not LangGraph's error, ends a run.
3. **Hidden rules found while building:**
   - LangGraph reads our type hints while the program runs. With
     `from __future__ import annotations` a type imported inside a function
     was not found, and every question failed (0 of 52) until we moved the
     import.
   - The checkpointer warned that it will block our own data types in a
     future version. We had to list our 4 types as safe.
   - A checkpointer needs a `thread_id` on every call, or it refuses to run.
4. **State reducers:** `messages` uses `operator.add`, so a node must return
   only the new messages. Returning the whole list would double it, silently.
5. **Dependencies:** `langgraph` brings 40 packages, including
   `langchain-core` and `langsmith`. Our loop needs none. LangSmith sends
   traces to LangChain's servers only if `LANGSMITH_TRACING` is set; keep it
   unset, so company data never leaves.
6. **Speed:** about 1 ms more per question, and 4 ms with checkpoints. That is
   small against a model call (hundreds of ms or more).

## What we did not use, and why
- **Prebuilt `create_react_agent` and LangChain chat models:** they bring
  their own message format, tool schema text and prompt glue. That breaks the
  4K context budget (ADR-0015), where we control every token, and the model
  socket would no longer be ours. That is the "hidden prompt text" risk.
- **`ToolNode`:** it expects LangChain tool objects. Our tools already run
  through the SQL guard and the trace rail.

## Consequences
- Any setup can switch loops in one line, and the run log keeps them apart.
- When Llama has a key, run the 52-fact exam on both loops and compare
  right answers, steps, cost and time.
- My pick for later: use checkpoints with `interrupt` only if we want a
  person to approve a step on the website.
