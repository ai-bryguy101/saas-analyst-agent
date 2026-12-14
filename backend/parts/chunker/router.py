"""Chunk router (spec 004, ADR-0020): reads each block's kind and fields and
sends it to the chunker made for that shape.

    blocks of one file ──> rules (first match wins) ──> runs of blocks
                                                         │
          message / time_window / turn / section / page / record_card / fallback_window
                                                         │
                                                      passages

Blocks next to each other that go to the same chunker travel as one run, so
a run of Slack messages packs into one time window, and a run of wiki
sections packs into one document. The router owns the size settings and
hands them to every chunker it calls, so one number changes chunk size for
the whole corpus.

The rules are data. A setup names a rule set ("v1", the default) or lists
its own rules, so a test can move one kind to another chunker without code.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from harness.registry import Part, get, register
from harness.types import Passage

from parts.chunker.blocks import BlockChunker, TimeSettings, blocks_of, to_passages


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kinds: list[str]                                   # block kinds this rule matches ("*" = any)
    fields_any: list[str] = Field(default_factory=list)   # match only if the block has one of these fields
    chunker: str                                       # a chunker part name


# Order matters: the first rule that matches a block wins.
# Never edit a rule set in place once an index was built with it: an index
# label (fingerprint) sees the name "v1", not the rules, so add "v2" instead.
RULES_V1: list[dict] = [
    # Emails: one passage per message. HL7 and other machine messages: a card each.
    {"kinds": ["message"], "fields_any": ["subject"], "chunker": "message"},
    {"kinds": ["message"], "fields_any": ["control_id", "event"], "chunker": "record_card"},
    # Chat messages and log lines: packed by time.
    {"kinds": ["message", "message_html", "log", "log_header"], "chunker": "time_window"},
    # Calls and meetings: speaker turns and caption cues.
    {"kinds": ["turn", "cue"], "chunker": "turn"},
    # Documents: headings and the text under them.
    {"kinds": ["title", "header", "section", "heading", "paragraph", "comment", "notes",
               "slide", "code", "listing", "sheet", "formulas", "title_rows", "fragment",
               "lines", "quirk"], "chunker": "section"},
    # Pages: PDF pages, scans and photos (image text and machine description).
    {"kinds": ["page", "image_text", "machine_description"], "chunker": "page"},
    # One record, one card.
    {"kinds": ["record", "soap_message", "event", "fields", "call_meta", "properties",
               "table_text", "table_summary", "image_info", "transaction", "form_field",
               "element", "edge", "shape", "diagram"], "chunker": "record_card"},
]


RULE_SETS: dict[str, list[dict]] = {"v1": RULES_V1}


class RouterSettings(TimeSettings):
    rule_set: str = "v1"                    # a named set of rules from RULE_SETS
    rules: list[Rule] | None = None         # your own rules instead of the named set
    fallback: str = "fallback_window"


def file_title(blocks: list[dict]) -> str:
    """A short name for the whole file, put on top of its section and turn
    passages so a passage cut from the middle still says what it is from."""
    for b in blocks:
        f = b.get("fields") or {}
        if b["kind"] in ("title", "call_meta") and f.get("title"):
            return str(f["title"])[:150]
        if b["kind"] == "title" and b.get("text"):
            return b["text"].split("\n", 1)[0][:150]
    return ""


@register("chunker", "router")
class Router(Part):
    """Picks a chunker per block by kind and fields (ADR-0020)."""
    Settings = RouterSettings

    def __init__(self, settings=None):
        super().__init__(settings)
        if self.s.rules is not None:
            self.rules = self.s.rules
        elif self.s.rule_set in RULE_SETS:
            self.rules = [Rule(**r) for r in RULE_SETS[self.s.rule_set]]
        else:
            raise ValueError(f"unknown rule_set {self.s.rule_set!r}; known: {', '.join(RULE_SETS)}")
        names = {r.chunker for r in self.rules} | {self.s.fallback}
        shared = {"max_tokens": self.s.max_tokens, "overlap": self.s.overlap}
        self.chunkers: dict[str, BlockChunker] = {}
        for n in sorted(names):
            cls = get("chunker", n)
            if not issubclass(cls, BlockChunker):
                raise ValueError(f"router rule names chunker {n!r}, which does not read blocks")
            extra = {"gap_minutes": self.s.gap_minutes} if "gap_minutes" in cls.Settings.model_fields else {}
            self.chunkers[n] = cls(cls.Settings(**shared, **extra))

    def pick(self, block: dict) -> str:
        f = block.get("fields") or {}
        for r in self.rules:
            if (block["kind"] in r.kinds or "*" in r.kinds) and (
                    not r.fields_any or any(k in f for k in r.fields_any)):
                return r.chunker
        return self.s.fallback

    def runs(self, blocks: list[dict]) -> list[tuple[str, list[dict]]]:
        out: list[tuple[str, list[dict]]] = []
        for b in blocks:
            name = self.pick(b)
            if out and out[-1][0] == name:
                out[-1][1].append(b)
            else:
                out.append((name, [b]))
        return out

    def chunk(self, doc, tokenizer) -> list[Passage]:
        blocks = blocks_of(doc)
        if not blocks:
            if not doc.text.strip():
                return []
            blocks = [{"seq": 0, "kind": "text", "text": doc.text, "locator": "whole file"}]
        return self.chunk_blocks(doc.path, blocks, tokenizer)

    def chunk_blocks(self, path: str, blocks: list[dict], tok) -> list[Passage]:
        context = {"title": file_title(blocks)}
        pieces, owners = [], []
        for name, run in self.runs(blocks):
            got = self.chunkers[name].pieces(run, tok, context)
            pieces += got
            owners += [name] * len(got)
        return to_passages(path, owners, pieces, tok)
