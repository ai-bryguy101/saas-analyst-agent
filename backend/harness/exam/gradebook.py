"""Bryan's marks on written answers (O2: code checks plus a human grader).

A mark is stored against the fact and a hash of the exact answer text, so an
identical answer in a later run reuses his mark and he never grades the same
words twice. Marks live in results/grades.jsonl."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path


def answer_sha(fact_id: str, text: str) -> str:
    """Hash of the answer's words. Citation numbers like [2] are left out, so
    the same words with different citations keep one mark; sources are
    checked by code separately."""
    words = re.sub(r"\s*\[\d+\]", "", text)
    words = re.sub(r"\s+", " ", words).strip()
    return hashlib.sha256(f"{fact_id}\n{words}".encode()).hexdigest()[:16]


@dataclass
class Mark:
    fact_id: str
    answer_sha: str
    mark: str          # right | wrong
    note: str
    at: str
    run_id: str


class GradeBook:
    def __init__(self, path: Path):
        self.path = path
        self.marks: dict[tuple[str, str], Mark] = {}
        if path.exists():
            for line in path.read_text().splitlines():
                if line.strip():
                    m = Mark(**json.loads(line))
                    self.marks[(m.fact_id, m.answer_sha)] = m   # newest wins

    def get(self, fact_id: str, sha: str) -> Mark | None:
        return self.marks.get((fact_id, sha))

    def mark(self, fact_id: str, sha: str, mark: str, note: str = "", run_id: str = "") -> Mark:
        if mark not in ("right", "wrong"):
            raise ValueError("mark must be right or wrong")
        m = Mark(fact_id, sha, mark, note.strip(),
                 dt.datetime.now().isoformat(timespec="seconds"), run_id)
        self.marks[(fact_id, sha)] = m
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(m.__dict__) + "\n")
        return m
