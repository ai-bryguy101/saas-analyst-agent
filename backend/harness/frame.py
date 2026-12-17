"""The frame (HR-001..HR-005): builds the 11 parts from a setup, builds or
reuses the index for the setup's fingerprint, and runs a question through
the loop with the rails around it."""
from __future__ import annotations

import datetime as dt
import json
import time
from dataclasses import dataclass
from pathlib import Path

from harness import registry
from harness.context import LoopContext, ToolContext
from harness.exam.facts import load_facts, resolve_trail
from harness.paths import index_root, repo_root
from harness.rails import citations
from harness.rails.spend import SpendMeter, attach_spend, cost_of, load_prices
from harness.rails.sql_guard import SqlGuard
from harness.rails.trace import Trace
from harness.setup import Setup
from harness.types import Answer, SourceDoc


@dataclass
class IndexInfo:
    fingerprint: str
    reused: bool
    passages: int
    seconds: float
    path: Path


def corpus_files(setup: Setup, root: Path) -> list[str]:
    c = setup.corpus
    if c.files == "trails":
        files = sorted({p for f in load_facts(root) for line in f.trail
                        for p in resolve_trail(line, root)})
    else:
        base = root / c.root
        files = sorted(str(p.relative_to(root)) for p in base.rglob("*") if p.is_file())
    return files[: c.max_files] if c.max_files else files


def read_doc(root: Path, rel: str, max_bytes: int, parser=None) -> SourceDoc:
    """Read one corpus file through the parser slot (slot 11, ADR-0019)."""
    if parser is None:
        parser = registry.build("parser", "raw_text", {})
    return parser.read(root, rel, max_bytes)


class Frame:
    def __init__(self, setup: Setup, spend: SpendMeter | None = None,
                 root: Path | None = None):
        self.setup = setup
        self.root = root or repo_root()
        self.parts = {slot: registry.build(slot, c.part, c.settings)
                      for slot, c in setup.parts.items()}
        self.spend = spend or SpendMeter(load_prices(), run_cap_usd=0.0,
                                         monthly_cap_usd=setup.budget.monthly_cap_usd)
        # One meter for every paid call (ADR-0025): the embedder and the
        # parser's image reader check and write the same ledger as the model.
        # With no meter given, those parts keep their own real-ledger meter.
        if spend is not None:
            attach_spend(self.parts.values(), spend)
        # sql.tables picks what run_sql may read (ADR-0023): the SQL exam's
        # 10 tables, or every analytics table step 2 loaded. The analytics
        # allowlist needs the database, so it is read on the first question.
        from harness.sqlexam.tables import TABLES
        self.sql_guard = SqlGuard(allowed_tables=set(TABLES))
        self.analytics = None
        self.index: IndexInfo | None = None

    def open_analytics(self, log=print):
        if self.analytics is None and self.setup.sql.tables == "analytics":
            from harness.analytics import Analytics
            self.analytics = Analytics.open(self.setup, self.root, self.parts["embedder"],
                                            index_root(), log)
            self.sql_guard = SqlGuard(allowed_tables=set(self.analytics.allowed))
        return self.analytics

    @property
    def model_id(self) -> str:
        return self.parts["llm"].model_id

    def ensure_index(self, log=print) -> IndexInfo:
        fp = self.setup.fingerprint()
        path = index_root() / fp
        store = self.parts["store"]
        t0 = time.perf_counter()
        if store.open(path):
            if hasattr(store, "get_meta"):         # Postgres: stop on an index from an older parse
                from harness.ingest.build import check_fresh
                check_fresh(self.setup, store, self.root)
            self.index = IndexInfo(fp, True, store.count(), 0.0, path)
            return self.index
        if hasattr(store, "begin"):            # Postgres: built by `harness ingest` (spec 004)
            from harness.ingest.build import build
            log(f"index {fp} is not in Postgres yet; running ingest (passages only)")
            build(self.setup, self.parts, self.root, skip_tables=True, log=log)
            self.index = IndexInfo(fp, False, store.count(), time.perf_counter() - t0, path)
            return self.index
        tok, chunker, emb = self.parts["tokenizer"], self.parts["chunker"], self.parts["embedder"]
        files = corpus_files(self.setup, self.root)
        log(f"building index {fp} from {len(files)} files")
        total = 0
        for rel in files:
            doc = read_doc(self.root, rel, self.setup.corpus.max_bytes_per_file, self.parts["parser"])
            passages = chunker.chunk(doc, tok)
            if not passages:
                continue
            vectors = emb.embed([p.text for p in passages], "document")
            store.add(passages, vectors)
            total += len(passages)
        store.finish()
        manifest = {"fingerprint": fp, "built_at": dt.datetime.now().isoformat(timespec="seconds"),
                    "files": len(files), "passages": total, "corpus": self.setup.corpus.model_dump(),
                    "parts": {s: self.setup.parts[s].model_dump()
                              for s in ("parser", "tokenizer", "chunker", "embedder", "store")}}
        path.mkdir(parents=True, exist_ok=True)
        (path / "manifest.json").write_text(json.dumps(manifest, indent=1))
        self.index = IndexInfo(fp, False, total, time.perf_counter() - t0, path)
        return self.index

    def ask(self, question: str) -> tuple[Answer, Trace]:
        if self.index is None:
            self.ensure_index()
        self.open_analytics()
        trace = Trace(question=question)
        trace.add("setup", parts=self.setup.slot_lines(), fingerprint=self.index.fingerprint)
        p = self.parts
        tool_ctx = ToolContext(store=p["store"], embedder=p["embedder"], retriever=p["retriever"],
                               reranker=p["reranker"], sql_guard=self.sql_guard, trace=trace,
                               search_k=self.setup.run.search_k,
                               sql_profiler=self.setup.sql.profiler,
                               sql_profile_tables=self.setup.sql.profile_tables,
                               analytics=self.analytics)
        ctx = LoopContext(model=p["llm"], tools=p["tools"], prompts=p["prompts"],
                          tool_ctx=tool_ctx, spend=self.spend, trace=trace,
                          max_steps=self.setup.run.max_steps, max_tokens=self.setup.run.max_tokens)
        t0 = time.perf_counter()
        spent0 = self.spend.spent_run
        result = p["loop"].run(question, ctx)
        seconds = time.perf_counter() - t0
        fetched = result.fetched_ids | tool_ctx.fetched_ids
        clean, cites, dropped = citations.check(result.text, fetched, p["store"].get)
        trace.add("rail", "citations", kept=[c.passage_id for c in cites], dropped=dropped)
        cost = self.spend.spent_run - spent0
        if cost == 0 and result.usage.input_tokens:
            cost = cost_of(self.spend.price(result.model_id), result.usage)
        answer = Answer(question=question, text=clean, raw_text=result.text, citations=cites,
                        dropped_citations=dropped, usage=result.usage, cost_usd=cost,
                        seconds=seconds, model_id=result.model_id, steps=result.steps,
                        stop_reason=result.stop_reason,
                        tool_calls=sum(1 for st in trace.steps if st["kind"] == "tool"),
                        queries=list(tool_ctx.queries))
        return answer, trace


def code_version(root: Path) -> str:
    head = root / ".git" / "HEAD"
    try:
        import subprocess
        sha = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--", "backend", "setups"],
                               capture_output=True, text=True, timeout=5).stdout.strip()
        return sha + ("+dirty" if dirty else "") if sha else "unknown"
    except Exception:
        return head.read_text().strip() if head.exists() else "unknown"
