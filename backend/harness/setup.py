"""Setup files (HR-002): YAML naming one part per slot, checked before any
model call. A slot line can be a bare part name or a mapping with `part:`
plus that part's settings, so a swap is a one-line change (HC-002)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from harness import registry
from harness.slots import INGEST_SLOTS, SLOT_DEFAULTS, SLOTS


class SetupError(ValueError):
    pass


class PartChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    part: str
    settings: dict[str, Any] = Field(default_factory=dict)


class Corpus(BaseModel):
    """Which raw files get indexed. `trails` = only files named in the answer
    key's trails (small, for stand-ins); `all` = everything under root."""
    model_config = ConfigDict(extra="forbid")
    root: str = "data/raw"
    files: Literal["trails", "all"] = "trails"
    max_files: int | None = None
    max_bytes_per_file: int = 200_000


class Budget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    monthly_cap_usd: float = 10.0      # ADR-0005
    est_input_tokens_per_question: int = 12_000
    est_output_tokens_per_question: int = 1_500


class Run(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_steps: int = 8
    max_tokens: int = 1500
    search_k: int = 8


class SqlOptions(BaseModel):
    """SQL helpers (ADR-0017). Plan-first reasoning is always on, so it has no
    switch. The profiler is a switch so the SQL exam can measure what it adds."""
    model_config = ConfigDict(extra="forbid")
    profiler: bool = False        # automatic table profiler: notes replace the plain schema
    profile_tables: int = 0       # with the profiler on: notes for the k closest tables; 0 = all
    # ADR-0023: which tables the agent's SQL reads. "exam" = the SQL exam's 10
    # tables (schema sqlexam); "analytics" = every table step 2 loaded, found
    # by the table finder (find_tables cards per describe_schema call).
    tables: Literal["exam", "analytics"] = "exam"
    find_tables: int = 6


class Setup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    description: str = ""
    corpus: Corpus = Field(default_factory=Corpus)
    budget: Budget = Field(default_factory=Budget)
    run: Run = Field(default_factory=Run)
    sql: SqlOptions = Field(default_factory=SqlOptions)
    parts: dict[str, PartChoice]

    def is_default(self, slot: str) -> bool:
        """True when a slot added later (the parser) holds its default part
        with default settings: it is then left out of IDs and fingerprints,
        so every setup made before the slot existed keeps its ID and index."""
        c = self.parts[slot]
        return slot in SLOT_DEFAULTS and c.part == SLOT_DEFAULTS[slot] and not c.settings

    def fingerprint(self) -> str:
        """Index label (HR-003): only what shapes the index goes in."""
        basis = {"corpus": self.corpus.model_dump(),
                 **{s: self.parts[s].model_dump() for s in INGEST_SLOTS if not self.is_default(s)}}
        blob = json.dumps(basis, sort_keys=True).encode()
        return hashlib.sha256(blob).hexdigest()[:12]

    def canonical(self) -> dict:
        """What makes two setups the same (HR-010): every part with its
        settings filled in from defaults, the corpus and the run limits. The
        name, description and budget are left out, so renaming a file keeps
        its ID and changing a part's setting gives a new one."""
        parts = {}
        for slot in SLOTS:
            if self.is_default(slot):
                continue
            c = self.parts[slot]
            cls = registry.get(slot, c.part)
            parts[slot] = {"part": c.part,
                           "settings": registry.settings_model(cls)(**c.settings).model_dump()}
        out = {"parts": parts, "corpus": self.corpus.model_dump(), "run": self.run.model_dump()}
        if self.sql != SqlOptions():
            # only when a switch is moved, so every setup made before the
            # switches existed keeps its ID; profiler on gives a new ID
            # fields added later count only when moved, for the same reason
            later = {"tables": "exam", "find_tables": 6}
            out["sql"] = self.sql.model_dump(
                exclude={k for k, v in later.items() if getattr(self.sql, k) == v})
        return out

    def setup_id(self) -> str:
        """Hash ID, e.g. s-3f9a2c1b (L2 option C). The readable label S001 and
        the key back to these parts live in the run log's setups table."""
        blob = json.dumps(self.canonical(), sort_keys=True).encode()
        return "s-" + hashlib.sha256(blob).hexdigest()[:8]

    def slot_lines(self) -> dict[str, str]:
        out = {}
        for slot in SLOTS:
            c = self.parts[slot]
            extra = ", ".join(f"{k}={v}" for k, v in sorted(c.settings.items()))
            out[slot] = c.part + (f" ({extra})" if extra else "")
        return out

    def sql_line(self) -> str:
        s = self.sql
        out = (("profiler on" + (f", {s.profile_tables} tables" if s.profile_tables else ", all tables")
                if s.profiler else "profiler off") + ", plan first")
        if s.tables == "analytics":
            out = f"analytics tables, finder k={s.find_tables}, " + out.replace(", all tables", "")
        return out


def _normalise(raw_parts: Any) -> dict[str, dict]:
    if not isinstance(raw_parts, dict):
        raise SetupError("`parts` must be a mapping of slot: part")
    out = {}
    for slot, val in raw_parts.items():
        if isinstance(val, str):
            out[slot] = {"part": val}
        elif isinstance(val, dict) and set(val) == {"part", "settings"} and isinstance(val["settings"], dict):
            out[slot] = {"part": val["part"], "settings": dict(val["settings"])}   # saved form
        elif isinstance(val, dict) and "part" in val:
            v = dict(val)
            out[slot] = {"part": v.pop("part"), "settings": v}
        else:
            raise SetupError(f"slot {slot!r}: write a part name, or a mapping "
                             "with `part:` and its settings")
    return out


def parse_setup(data: dict, source: str = "<setup>") -> Setup:
    problems: list[str] = []
    if not isinstance(data, dict):
        raise SetupError(f"{source}: not a YAML mapping")
    data = dict(data)
    data["parts"] = _normalise(data.get("parts"))
    for slot, part in SLOT_DEFAULTS.items():
        data["parts"].setdefault(slot, {"part": part})
    for slot in SLOTS:
        if slot not in data["parts"]:
            problems.append(f"slot {slot!r} is empty; every slot needs a part")
    for slot in data["parts"]:
        if slot not in SLOTS:
            problems.append(f"unknown slot {slot!r}; slots are {', '.join(SLOTS)}")
    if problems:
        raise SetupError(f"{source}:\n  - " + "\n  - ".join(problems))
    try:
        setup = Setup(**data)
    except ValidationError as e:
        raise SetupError(f"{source}:\n{e}") from None
    for slot, choice in setup.parts.items():
        try:
            cls = registry.get(slot, choice.part)
            registry.settings_model(cls)(**choice.settings)
        except registry.UnknownPart as e:
            problems.append(str(e))
        except ValidationError as e:
            problems.append(f"{slot}/{choice.part} settings: "
                            + "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}"
                                        for x in e.errors()))
    if problems:
        raise SetupError(f"{source}:\n  - " + "\n  - ".join(problems))
    return setup


def load_setup(path: str | Path) -> Setup:
    p = Path(path)
    if not p.exists():
        raise SetupError(f"no setup file at {p}")
    return parse_setup(yaml.safe_load(p.read_text()), str(p))
