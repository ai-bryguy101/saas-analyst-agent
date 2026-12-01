# ADR-0012: A swappable agent harness with 10 slots and fixed rails

- Status: Accepted (open choices O1 and O2 in `specs/002-agent-harness/spec.md` still pending)
- Date: 2026-12-01
- Decider: Bryan

## Context
> Bryan, 2026-12-01: "I want to build out the AI Agent harness that is modular so we can swap out things like tokenization model, tools, databases, etc I want to make the frame of the Agent that we can plug different parts into and see how they perform."

Bryan answered a set of questions one at a time and confirmed the write-up
with "Sounds right". His answers: 10 swappable slots; one YAML file and one
command per setup, a web page with dropdowns later; run one setup for a while,
then change parts and compare, no grid search; a fixed exam plus a real-use log
with his thumbs up or down; metrics of right answers, right sources, cost and
speed; results in the terminal and in repo files first, a dashboard later;
built from scratch, with notes and plug-ins showing what LangChain, LlamaIndex
or LangGraph would have done ("both I want to do it from scratch but I want to
see what parts the frameworks would have made easier how they work and how I
could have used them to see the trade-offs"); cloud models now, local later
("Cloud now, local-ready").

## Options considered
1. **One fixed pipeline** (the 001 plan as written): least code, but every
   experiment means editing code, and results are hard to compare.
2. **Adopt a framework** (LangChain, LlamaIndex or LangGraph) as the frame:
   swappable parts for free, but the frame itself becomes a black box, which
   is the part Bryan wants to understand and show.
3. **Our own frame with slots and a registry**, framework parts allowed as
   plug-ins: more code up front, every seam visible and explainable.

## Decision
Option 3. The slots are: answering model, embedding model, chunking
tokenizer, chunker, retriever, reranker, data store, tools, prompts, agent
loop. The citation checker, SQL guard, spend meter, trace logger and exam
grader are fixed rails outside the slots, so safety never depends on a
swapped part and every comparison uses the same ruler.

## Consequences
- Every experiment is a setup file and a scorecard row, which is the
  portfolio story: "here is what each choice did to accuracy and cost".
- Swapping an ingest-side part (tokenizer, chunker, embedder, store) needs a
  new index; indexes are cached by a fingerprint of those parts.
- More code before the first real answer. ADR-0013 orders the work so the
  frame is proven with stand-ins first.
- Supersedes nothing; D1 to D9 (ADR-0004 to ADR-0011) become the parts of
  setup #1.
