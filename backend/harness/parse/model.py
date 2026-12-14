"""The shapes a reader hands back. Every reader, old format or new, gives the
same three things, so the chunkers never see raw files (ADR-0019)."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Block:
    """One labeled piece of text from a file.

    kind     what it is: heading, paragraph, message, record, page, cue,
             machine_description, ... (free text, but readers reuse words)
    text     the readable text. Searchable. Always data, never instructions.
    locator  where it came from inside the file: "line 12", "lines 40-90",
             "page 2", "message 3", "sheet Summary". A citation points here.
    fields   structured values when the source had them (from, subject, ...)
    tags     short flags: draft, deleted, hidden-sheet, machine-read, ..."""
    kind: str
    text: str
    locator: str
    fields: dict = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)


@dataclass
class Table:
    """Rows from a tabular source. Rows go to SQL, not to text chunks.
    `lines[i]` says where row i came from (a line number or a sheet row), so
    every database row keeps its source file and source line."""
    name: str                       # "rows", a sheet name, a table in a SQL dump
    columns: list[str]
    rows: list[list] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    # Optional (step 2, spec 004): a SQL type per column ("integer", "bigint",
    # "numeric", "timestamp"; anything else stays text), and a family name.
    # Tables of one family share their columns, so the loader also builds one
    # view over all of them (log_web_access = every web access log).
    types: dict[str, str] = field(default_factory=dict)
    family: str = ""

    def add(self, values: list, line) -> None:
        self.rows.append(values)
        self.lines.append(str(line))


@dataclass
class Parsed:
    """Everything one reader got out of one file."""
    blocks: list[Block] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)   # warnings for the coverage report
    cost_usd: float = 0.0                           # only the image reader spends

    def extend(self, other: "Parsed", prefix: str = "") -> None:
        """Merge a nested result (an archive member, a mail attachment)."""
        for b in other.blocks:
            b.locator = f"{prefix}{b.locator}" if prefix else b.locator
            self.blocks.append(b)
        for t in other.tables:
            t.name = f"{prefix}{t.name}" if prefix else t.name
            self.tables.append(t)
        self.notes += [f"{prefix}{n}" for n in other.notes]
        self.cost_usd += other.cost_usd


class ReadError(Exception):
    """A reader could not read the file. The run logs it and carries on."""
