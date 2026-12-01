"""Citation check rail (ADR-0007): an answer may only cite passages the agent
actually fetched in this run. Anything else is removed and recorded."""
from __future__ import annotations

import re

from harness.types import Citation

MARKER = re.compile(r"\[cite:([^\]\s]+)\]")


def check(raw_text: str, fetched_ids: set[str], lookup) -> tuple[str, list[Citation], list[str]]:
    """Return (clean text with [n] markers, kept citations, dropped ids).
    `lookup(pid)` returns the Passage for a fetched id."""
    kept: dict[str, Citation] = {}
    dropped: list[str] = []

    def repl(m: re.Match) -> str:
        pid = m.group(1)
        if pid not in fetched_ids:
            if pid not in dropped:
                dropped.append(pid)
            return ""
        if pid not in kept:
            p = lookup(pid)
            kept[pid] = Citation(len(kept) + 1, pid,
                                 p.source_file if p else pid.split("#")[0],
                                 p.locator if p else "")
        return f"[{kept[pid].n}]"

    clean = MARKER.sub(repl, raw_text)
    clean = re.sub(r"[ \t]+([.,;:])", r"\1", clean)
    clean = re.sub(r"[ \t]{2,}", " ", clean).strip()
    return clean, list(kept.values()), dropped
