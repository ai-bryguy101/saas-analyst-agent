"""Load the answer key and resolve each fact's trail to real files."""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

from harness.paths import repo_root

GradeMode = Literal["code", "human", "both"]


@dataclass
class Fact:
    id: str
    question: str
    answer: str
    trail: list[str]                 # raw trail lines from the answer key
    values: object = None
    difficulty: str = ""
    kind: str = ""
    traps: list[str] = field(default_factory=list)
    heldout: bool = False

    @property
    def mode(self) -> GradeMode:
        """O2, Bryan: code checks plus a human grader. Facts with exact
        values are checked by code; facts with none are his to mark; "why"
        questions with values need both."""
        if self.values in (None, {}, []):
            return "human"
        if self.question.lower().startswith(("why", "how come")):
            return "both"
        return "code"

    @property
    def split(self) -> str:
        return "heldout" if self.heldout else "tuning"


def trail_pattern(line: str) -> str:
    """'path (note)' -> 'path'; 'outer.zip -> inner' -> 'outer.zip'."""
    p = line.split(" (")[0].split(" -> ")[0].strip()
    return p.rstrip(",")


def resolve_trail(line: str, root: Path) -> list[str]:
    """Files on disk that a trail line points at (glob, folder, prefix or exact)."""
    pat = trail_pattern(line)
    if any(ch in pat for ch in "*?["):
        hits = sorted(str(p.relative_to(root)) for p in root.glob(pat) if p.is_file())
    elif (root / pat).is_file():
        hits = [pat]
    elif (root / pat).is_dir():
        hits = sorted(str(p.relative_to(root)) for p in (root / pat).rglob("*") if p.is_file())
    else:
        parent = (root / pat).parent
        stem = (root / pat).name
        hits = sorted(str(p.relative_to(root)) for p in parent.glob(stem + "*")
                      if p.is_file()) if parent.is_dir() else []
    return hits


def source_in_trail(source_file: str, trail: list[str]) -> bool:
    for line in trail:
        pat = trail_pattern(line)
        if source_file == pat or fnmatch.fnmatch(source_file, pat) \
                or (source_file.startswith(pat) and "*" not in pat):
            return True
    return False


def load_facts(root: Path | None = None) -> list[Fact]:
    root = root or repo_root()
    data = yaml.safe_load((root / "data" / "GOLDEN_FACTS.yaml").read_text())
    held = set(yaml.safe_load((root / "data" / "exam" / "heldout.yaml").read_text())["heldout"])
    facts = []
    for f in data["facts"]:
        facts.append(Fact(
            id=f["id"], question=f["question"], answer=f["answer"],
            trail=list(f["trail"]), values=f.get("values"),
            difficulty=f.get("difficulty", ""), kind=f.get("kind", ""),
            traps=list(f.get("traps", [])), heldout=f["id"] in held))
    return facts


def pick(facts: list[Fact], split: str = "all", only: list[str] | None = None) -> list[Fact]:
    out = [f for f in facts if split == "all" or f.split == split]
    if only:
        want = {o.strip().upper() for o in only}
        out = [f for f in out if f.id in want]
    return out
