"""Block chunkers (spec 004, ADR-0020). Each one cuts one shape of content.

The parser (slot 11, own_readers) already labels every piece of a file as a
block: kind, text, locator, fields, tags. These chunkers turn a run of blocks
into passages. The chunk router (router.py) picks which chunker gets which
blocks. Each chunker is also a part on its own, so a setup can name one
chunker for every block to compare against the router.

Every passage keeps:
  source_file   the raw file
  locator       where inside the file, built from the block locators
  meta          chunker name, block kinds, block seqs (for the coverage check),
                tags, and a few fields from the first block

A token here is whatever the tokenizer slot counts (whitespace words by
default). Sizes are limits, not targets: a passage is cut at a line or block
edge before it passes `max_tokens`.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field

from harness.registry import Part, register
from harness.types import Passage

FIELD_KEYS = 12          # fields copied into passage meta (first block only)
FIELD_CHARS = 200


class ChunkSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_tokens: int = Field(500, gt=10)    # the old fixed_window default (spec 002)
    overlap: int = Field(50, ge=0)         # tokens repeated at a cut inside one block


@dataclass
class Piece:
    """Text that will become one passage, with the blocks it came from."""
    text: str
    seqs: list[int]
    locator: str
    kinds: list[str]
    tags: list[str] = field(default_factory=list)
    fields: dict = field(default_factory=dict)


# --- helpers ----------------------------------------------------------------
def blocks_of(doc) -> list[dict]:
    """The labeled blocks of a SourceDoc, each with a `seq` (its order in the file)."""
    out = []
    for i, b in enumerate(doc.meta.get("blocks") or []):
        b = dict(b)
        b.setdefault("seq", i)
        out.append(b)
    return out


def _uniq(xs) -> list:
    return list(dict.fromkeys(x for x in xs if x))


def _fields(b: dict) -> dict:
    f = b.get("fields") or {}
    out = {}
    for k, v in list(f.items())[:FIELD_KEYS]:
        if isinstance(v, (str, int, float, bool)) or v is None:
            out[k] = v if not isinstance(v, str) else v[:FIELD_CHARS]
    return out


LINES_RE = re.compile(r"^(?P<pre>.*?)lines? (?P<a>\d+)(?:-(?P<b>\d+))?(?P<post>.*)$")


def sub_locator(loc: str, first: int, last: int, nlines: int) -> str:
    """Locator for lines first..last (0-based, inside the block's text).
    "lines 101-200" + lines 0..24 -> "lines 101-125"; any other locator gets
    "(lines 1-25 of 100)" after it, so a citation still points at the spot."""
    m = LINES_RE.match(loc)
    if m:
        a = int(m["a"])
        lo, hi = a + first, a + last
        span = f"line {lo}" if lo == hi else f"lines {lo}-{hi}"
        return f"{m['pre']}{span}{m['post']}"
    if first == 0 and last == nlines - 1:
        return loc
    return f"{loc} (lines {first + 1}-{last + 1} of {nlines})"


def span_locator(blocks: list[dict]) -> str:
    if len(blocks) == 1:
        return blocks[0]["locator"]
    a, b = blocks[0]["locator"], blocks[-1]["locator"]
    ma, mb = LINES_RE.match(a), LINES_RE.match(b)
    if ma and mb and ma["pre"] == mb["pre"]:
        return f"{ma['pre']}lines {ma['a']}-{mb['b'] or mb['a']}"
    return f"{a} to {b}"


def split_lines(text: str, tok, max_tokens: int, overlap: int) -> list[tuple[int, int, str]]:
    """Cut one text at line edges into windows of at most max_tokens.
    Returns (first line, last line, text), lines 0-based. A single line longer
    than max_tokens is cut by token spans. Windows after the first repeat about
    `overlap` tokens of lines from the end of the window before."""
    lines = text.split("\n")
    counts = [tok.count(ln) for ln in lines]
    if sum(counts) <= max_tokens:
        return [(0, len(lines) - 1, text)]
    out: list[tuple[int, int, str]] = []
    i = 0
    while i < len(lines):
        if counts[i] > max_tokens:                 # one very long line: cut by tokens
            spans = tok.spans(lines[i])
            step = max(1, max_tokens - overlap)
            for s in range(0, len(spans), step):
                win = spans[s: s + max_tokens]
                out.append((i, i, lines[i][win[0][0]: win[-1][1]]))
                if s + max_tokens >= len(spans):
                    break
            i += 1
            continue
        j, n = i, 0
        while j < len(lines) and counts[j] <= max_tokens and n + counts[j] <= max_tokens:
            n += counts[j]
            j += 1
        out.append((i, j - 1, "\n".join(lines[i:j])))
        if j >= len(lines):
            break
        back, k = 0, j
        while overlap and k - 1 > i and back + counts[k - 1] <= overlap:
            k -= 1
            back += counts[k]
        i = k if k < j else j
    return out


def cut_block(b: dict, tok, s: ChunkSettings, head: str = "") -> list[Piece]:
    """One block, cut into pieces if it is too long. `head` (a subject line,
    a heading) is repeated at the top of every piece after the first."""
    text = b.get("text") or ""
    parts = split_lines(text, tok, s.max_tokens, s.overlap)
    nlines = text.count("\n") + 1
    out = []
    for n, (a, z, t) in enumerate(parts):
        loc = b["locator"] if len(parts) == 1 else sub_locator(b["locator"], a, z, nlines)
        if n and head and not t.startswith(head):
            t = f"{head}\n{t}"
        out.append(Piece(t, [b["seq"]], loc, [b["kind"]], list(b.get("tags") or []), _fields(b)))
    return out


def pack(blocks: list[dict], tok, s: ChunkSettings, sep: str = "\n",
         breaks=None, head: str = "") -> list[Piece]:
    """Put whole blocks side by side until the next one would pass
    max_tokens. A block that is too long alone is cut by cut_block.
    `breaks(prev, cur)` returning True starts a new passage (a time gap)."""
    out: list[Piece] = []
    cur: list[dict] = []
    n = 0

    def flush():
        nonlocal cur, n
        if cur:
            text = sep.join(b.get("text") or "" for b in cur)
            if head:
                text = f"{head}\n{text}"
            out.append(Piece(text, [b["seq"] for b in cur], span_locator(cur),
                             _uniq(b["kind"] for b in cur),
                             _uniq(t for b in cur for t in (b.get("tags") or [])), _fields(cur[0])))
        cur, n = [], 0

    for b in blocks:
        c = tok.count(b.get("text") or "")
        if c > s.max_tokens:
            flush()
            out += cut_block(b, tok, s, head)
            continue
        if cur and (n + c > s.max_tokens or (breaks and breaks(cur[-1], b))):
            flush()
        cur.append(b)
        n += c
    flush()
    return out


def to_passages(path: str, chunker, pieces: list[Piece], tok) -> list[Passage]:
    """`chunker` is one name, or one name per piece (the router)."""
    names = chunker if isinstance(chunker, list) else [chunker] * len(pieces)
    out = []
    for p, name in zip(pieces, names):
        if not p.text.strip():
            continue
        first, last = p.seqs[0], p.seqs[-1]
        key = f"{first}" if first == last else f"{first}-{last}"
        pid = f"{path}#b{key}"
        out.append(Passage(pid, path, p.locator, p.text, {
            "chunker": name, "kinds": p.kinds, "seqs": p.seqs, "tags": p.tags,
            "fields": p.fields, "tokens": tok.count(p.text)}))
    # ids must be unique inside a file: a block cut in parts gets .1, .2, ...
    seen: dict[str, int] = {}
    for p in out:
        n = seen.get(p.id, 0)
        seen[p.id] = n + 1
    dup = {k for k, v in seen.items() if v > 1}
    count: dict[str, int] = {}
    for p in out:
        if p.id in dup:
            count[p.id] = count.get(p.id, 0) + 1
            p.id = f"{p.id}.{count[p.id]}"
    return out


class BlockChunker(Part):
    """Base: a chunker that reads labeled blocks. `chunk_blocks` is what the
    router calls; `chunk` lets a setup use the chunker alone."""
    Settings = ChunkSettings

    def chunk(self, doc, tokenizer):
        blocks = blocks_of(doc)
        if not blocks:                       # a parser with no blocks (raw_text)
            if not doc.text.strip():
                return []
            blocks = [{"seq": 0, "kind": "text", "text": doc.text, "locator": "whole file"}]
        return self.chunk_blocks(doc.path, blocks, tokenizer, context={})

    def chunk_blocks(self, path, blocks, tok, context) -> list[Passage]:
        return to_passages(path, self.part_name, self.pieces(blocks, tok, context), tok)

    def pieces(self, blocks, tok, context) -> list[Piece]:
        raise NotImplementedError


# --- the seven chunkers -----------------------------------------------------
@register("chunker", "message")
class MessageChunker(BlockChunker):
    """One passage per message (an email). A long message is cut at line
    edges, and each later part repeats its subject, sender and date."""

    def pieces(self, blocks, tok, context):
        out = []
        for b in blocks:
            f = b.get("fields") or {}
            head = " | ".join(f"{k}: {f[k]}" for k in ("subject", "from", "date") if f.get(k))
            out += cut_block(b, tok, self.s, head)
        return out


def _when(b: dict):
    f = b.get("fields") or {}
    for k in ("ts", "date_iso", "createdDateTime", "start", "first_time"):
        v = f.get(k)
        if v in (None, ""):
            continue
        try:
            return dt.datetime.fromtimestamp(float(v), dt.timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            pass
        try:
            d = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
        except ValueError:
            pass
        try:   # web access log time: 27/Jun/2025:00:28:28 -0400
            return dt.datetime.strptime(str(v), "%d/%b/%Y:%H:%M:%S %z")
        except ValueError:
            continue
    return None


class TimeSettings(ChunkSettings):
    gap_minutes: int = Field(60, ge=0)     # a quiet gap this long starts a new passage (0 = off)


@register("chunker", "time_window")
class TimeWindow(BlockChunker):
    """Chat messages and log lines, packed in time order until max_tokens or
    a quiet gap of `gap_minutes`. A long log block is cut at line edges, and
    its locator keeps the real line numbers."""
    Settings = TimeSettings

    def pieces(self, blocks, tok, context):
        gap = dt.timedelta(minutes=self.s.gap_minutes)

        def breaks(prev, cur):
            if not self.s.gap_minutes:
                return False
            a, b = _when(prev), _when(cur)
            return bool(a and b and abs(b - a) > gap)
        return pack(blocks, tok, self.s, breaks=breaks)


@register("chunker", "turn")
class TurnChunker(BlockChunker):
    """Call and meeting transcripts: consecutive speaker turns packed until
    max_tokens, never cutting inside a turn. The call title goes on top."""

    def pieces(self, blocks, tok, context):
        head = f"[{context['title']}]" if context.get("title") else ""
        return pack(blocks, tok, self.s, head=head)


@register("chunker", "section")
class SectionChunker(BlockChunker):
    """Documents by heading: a section is one passage; small sections next to
    each other share one; a long section is cut and keeps its heading on top.
    The document title goes on top of every passage."""

    def pieces(self, blocks, tok, context):
        title = context.get("title") or ""
        out = []
        for p in pack(blocks, tok, self.s, sep="\n\n"):
            if title and not p.text.startswith(title):
                p.text = f"[{title}]\n{p.text}"
            out.append(p)
        return out


@register("chunker", "page")
class PageChunker(BlockChunker):
    """One passage per page (PDF pages, scanned and photographed pages). The
    image text and the machine description stay apart, so a citation shows
    which one it used. A long page is cut at line edges."""

    def pieces(self, blocks, tok, context):
        out = []
        for b in blocks:
            out += cut_block(b, tok, self.s)
        return out


@register("chunker", "record_card")
class RecordCard(BlockChunker):
    """One passage per record (a ticket, an invoice, a SOAP message, a
    calendar event, a table summary): the record's own "field: value" text.
    Rows of tabular files go to SQL tables, not here."""

    def pieces(self, blocks, tok, context):
        out = []
        for b in blocks:
            out += cut_block(b, tok, self.s)
        return out


@register("chunker", "fallback_window")
class FallbackWindow(BlockChunker):
    """Anything no other chunker claims: blocks side by side until
    max_tokens, cut at line edges with `overlap` tokens repeated."""

    def pieces(self, blocks, tok, context):
        return pack(blocks, tok, self.s)
