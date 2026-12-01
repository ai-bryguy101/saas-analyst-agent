"""Trace rail: every step of every question, so two runs can be compared
line by line (HR-006)."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Trace:
    question: str = ""
    steps: list[dict] = field(default_factory=list)
    _t0: float = field(default_factory=time.perf_counter)

    def add(self, kind: str, slot: str = "", **detail) -> None:
        self.steps.append({"t": round(time.perf_counter() - self._t0, 4),
                           "kind": kind, "slot": slot, **detail})

    def to_dict(self) -> dict:
        return {"question": self.question, "steps": self.steps}

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=1, default=str))
