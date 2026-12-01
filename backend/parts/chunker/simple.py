"""Two simple chunkers. The shape-aware chunker (ADR-0007, D4) arrives in
001 phase 2 as another part in this slot."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from harness.registry import Part, register
from harness.types import Passage


@register("chunker", "whole_file")
class WholeFile(Part):
    """One passage per file, cut at `max_tokens`. Vague citations, but $0."""

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        max_tokens: int = 2000

    def chunk(self, doc, tokenizer):
        spans = tokenizer.spans(doc.text)
        if not spans:
            return []
        end = spans[min(len(spans), self.s.max_tokens) - 1][1]
        return [Passage(f"{doc.path}#whole", doc.path, "whole file", doc.text[:end],
                        {"tokens": min(len(spans), self.s.max_tokens)})]


@register("chunker", "fixed_window")
class FixedWindow(Part):
    """Every `size` tokens with `overlap`. Cuts mid-sentence and mid-row."""

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        size: int = Field(500, gt=0)
        overlap: int = Field(50, ge=0)
        max_chunks_per_file: int = 40

    def chunk(self, doc, tokenizer):
        spans = tokenizer.spans(doc.text)
        step = max(1, self.s.size - self.s.overlap)
        out = []
        for start in range(0, len(spans), step):
            win = spans[start: start + self.s.size]
            if not win or len(out) >= self.s.max_chunks_per_file:
                break
            a, b = win[0][0], win[-1][1]
            loc = f"tokens {start}-{start + len(win) - 1}"
            out.append(Passage(f"{doc.path}#t{start}", doc.path, loc, doc.text[a:b],
                               {"tokens": len(win)}))
            if start + self.s.size >= len(spans):
                break
        return out
