"""JSON documents (family "structured"): exports, API dumps, chat archives.

One reader for every single-document JSON file. It finds the records in the
file and decides, by their shape, what they become:

- chat messages (Slack day files, Teams/Graph "value" lists) -> one
  "message" block each, no table: thousands of tiny chat tables help nobody;
- records with long text (tickets, Jira issues) -> one "record" block each,
  plus a table when there are 20 or more, so SQL can count them;
- plain records (users, organizations, webhook events) -> a table and a
  summary block;
- call recordings (Gong) -> one "turn" block per speaker turn, with names;
- anything else -> "key: value" line blocks of the flattened document.

Quirks handled: NaN/Infinity (kept as the strings "NaN"/"Infinity" in the
blocks), duplicate keys (both values kept, the second as "key (2)", with a
note), very deep nesting (flattened to 50 levels, then noted), files cut off
in the middle (complete records kept, with a note), HTML inside string
values (tags stripped in block text; the table keeps the raw value).

Each record keeps the line where it starts in the file."""
from __future__ import annotations

import html
import json
import re
import sys

from harness.parse.model import Block, Parsed, ReadError, Table
from harness.parse.readers.base import Reader, flatten, kv_text, reader
from harness.parse.textcodec import decode

TEXT_KEYS = ("text", "body", "body.content", "message", "content", "html_body")
TIME_KEYS = ("ts", "createdDateTime", "created_at", "date", "timestamp", "time")
_TAG = re.compile(r"<(/?[a-zA-Z][^<>]{0,200}|br\s*/?)>")


def strip_html(s: str) -> str:
    if "<" not in s or not _TAG.search(s):
        return s
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", s)
    s = _TAG.sub("", s)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(s)).strip()


class _Decoder:
    """json with duplicate keys kept and noted."""

    def __init__(self):
        self.dups: list[str] = []
        self.dec = json.JSONDecoder(object_pairs_hook=self._pairs)

    def _pairs(self, pairs):
        out: dict = {}
        for k, v in pairs:
            if k in out:
                n = 2
                while f"{k} ({n})" in out:
                    n += 1
                self.dups.append(k)
                k = f"{k} ({n})"
            out[k] = v
        return out

    def loads(self, s: str):
        return self.dec.decode(s)

    def elements(self, text: str, start: int):
        """Yield (offset, value) for each element of the array whose '[' is at
        `start`. Stops quietly where the text is cut off; returns the count of
        complete elements through StopIteration.value."""
        i = start + 1
        n = len(text)
        ws = " \t\r\n"
        while True:
            while i < n and text[i] in ws:
                i += 1
            if i >= n or text[i] == "]":
                return
            try:
                val, end = self.dec.raw_decode(text, i)
            except json.JSONDecodeError:
                raise _CutOff(i)
            yield i, val
            i = end
            while i < n and text[i] in ws:
                i += 1
            if i < n and text[i] == ",":
                i += 1


class _CutOff(Exception):
    def __init__(self, offset):
        self.offset = offset


def _line(text: str, offset: int, cache: dict) -> int:
    # Count newlines incrementally: records come in file order.
    last_off, last_line = cache.get("pos", (0, 1))
    if offset < last_off:
        last_off, last_line = 0, 1
    line = last_line + text.count("\n", last_off, offset)
    cache["pos"] = (offset, line)
    return line


def _record_list(doc):
    """(path, list) of the main list of records in the document, or None."""
    if isinstance(doc, list) and doc and sum(isinstance(x, dict) for x in doc) >= 0.8 * len(doc):
        return "", doc
    if isinstance(doc, dict):
        best = None
        for k, v in doc.items():
            if isinstance(v, list) and v and sum(isinstance(x, dict) for x in v) >= 0.8 * len(v):
                if best is None or len(v) > len(best[1]):
                    best = (k, v)
        return best
    return None


def _flat_row(rec: dict) -> dict:
    """One level of columns: nested dicts become dotted keys, lists stay JSON."""
    out: dict = {}

    def walk(obj, prefix, depth):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, dict) and depth < 4:
                walk(v, key, depth + 1)
            elif isinstance(v, (list, dict)):
                out[key] = json.dumps(v, ensure_ascii=False) if v else None
            else:
                out[key] = v
    walk(rec, "", 0)
    return out


def _scalar_text(v) -> str:
    if isinstance(v, float) and v != v:
        return "NaN"
    if isinstance(v, float) and v in (float("inf"), float("-inf")):
        return "Infinity" if v > 0 else "-Infinity"
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def _prose_fields(rec: dict) -> dict:
    out = {}
    for k, v in flatten(rec).items():
        if v in (None, "", [], {}):
            continue
        out[k] = strip_html(v) if isinstance(v, str) else _scalar_text(v)
    return out


def _has(rec: dict, keys) -> bool:
    flat = _flat_row(rec)
    return any(flat.get(k) not in (None, "") for k in keys)


@reader
class JsonReader(Reader):
    name = "json"
    version = 1
    types = ("json",)
    family = "structured"
    PROSE_LEN = 60
    TABLE_MIN = 20

    def read(self, data, path, ctx):
        text, enc, notes = decode(data)
        out = Parsed(notes=list(notes))
        d = _Decoder()
        old = sys.getrecursionlimit()
        sys.setrecursionlimit(max(old, 20000))
        try:
            try:
                doc = d.loads(text)
                cut = None
            except json.JSONDecodeError as e:
                doc, cut = self._salvage(text, d, e)
        finally:
            sys.setrecursionlimit(old)
        if d.dups:
            out.notes.append(f"duplicate keys kept as 'key (2)': {', '.join(sorted(set(d.dups)))}")
            out.blocks.append(Block("quirk", "Duplicate keys in this file: " + ", ".join(sorted(set(d.dups)))
                                    + ". The later value is kept as 'key (2)'.", "whole file",
                                    tags=["duplicate-keys"]))
        if cut:
            out.notes.append(cut)
        if isinstance(doc, dict) and "transcript" in doc and "metaData" in doc:
            self._gong(doc, text, out)
            return out
        found = _record_list(doc)
        if not found:
            self._kv(doc, out)
            return out
        key, records = found
        self._records(doc, key, records, text, d, out)
        return out

    # --- shapes ---------------------------------------------------------
    def _records(self, doc, key, records, text, d, out: Parsed):
        lines = self._lines(text, key, len(records), d)
        where = f"{key}[{{i}}]" if key else "[{i}]"
        if isinstance(doc, dict):  # scalars beside the list: committee name, totals
            head = {k: v for k, v in doc.items() if k != key and not isinstance(v, (list, dict))}
            if head:
                out.blocks.append(Block("header", kv_text({k: _scalar_text(v) for k, v in head.items()}),
                                        "top of file", fields=head))
        recs = [r for r in records if isinstance(r, dict)]
        chat = sum(1 for r in recs if _has(r, TEXT_KEYS) and _has(r, TIME_KEYS)) >= 0.8 * len(recs)
        # Prose means words: URLs, IDs and JSON lists do not count.
        longest = [max((len(v) for v in _flat_row(r).values()
                        if isinstance(v, str) and v.count(" ") >= 5 and not v.startswith(("[", "{"))),
                       default=0) for r in recs]
        prose = chat or (sum(longest) / max(1, len(recs))) >= self.PROSE_LEN
        if prose:
            kind = "message" if chat else "record"
            for i, r in enumerate(recs):
                f = _prose_fields(r)
                out.blocks.append(Block(kind, kv_text(f), f"{where.format(i=i)} (line {lines[i]})",
                                        fields=f))
        if not chat and (not prose or len(recs) >= self.TABLE_MIN):
            rows = [_flat_row(r) for r in recs]
            cols: list[str] = []
            seen = set()
            for r in rows:
                for c in r:
                    if c not in seen:
                        seen.add(c)
                        cols.append(c)
            t = Table(key or "records", cols)
            for r, ln in zip(rows, lines):
                t.add([_scalar_text(r.get(c)) if isinstance(r.get(c), float) else r.get(c) for c in cols],
                      f"line {ln}")
            out.tables.append(t)
            out.blocks.append(Block("table_summary",
                                    f"Table {t.name}: {len(rows)} records, {len(cols)} columns.\n"
                                    f"Columns: {', '.join(cols[:60])}" + (" ..." if len(cols) > 60 else ""),
                                    f"{key or 'top-level list'} (line {lines[0] if lines else 1})",
                                    fields={"table": t.name, "rows": len(rows), "columns": cols}))

    def _lines(self, text, key, count, d) -> list[int]:
        """Start line of each record, found by walking the array in the text."""
        if key:
            m = re.search(r'"' + re.escape(key) + r'"\s*:\s*\[', text)
            start = m.end() - 1 if m else None
        else:
            start = text.find("[")
        out: list[int] = []
        if start is not None and start >= 0:
            cache: dict = {}
            try:
                for off, _v in d.elements(text, start):
                    out.append(_line(text, off, cache))
            except _CutOff:
                pass
        if len(out) < count:
            out += [out[-1] if out else 1] * (count - len(out))
        return out[:count]

    def _gong(self, doc, text, out: Parsed):
        meta = doc.get("metaData") or {}
        names = {p.get("id"): p.get("name") or f"{p.get('affiliation', 'unknown')} speaker {p.get('id')}"
                 for p in doc.get("parties") or [] if isinstance(p, dict)}
        out.blocks.append(Block("call_meta", kv_text(_prose_fields({"metaData": meta, "parties": doc.get("parties")})),
                                "metaData", fields={k: meta.get(k) for k in ("id", "title", "started", "duration")}))
        for i, turn in enumerate(doc.get("transcript") or []):
            sents = turn.get("sentences") or []
            if not sents:
                continue
            who = names.get(turn.get("speakerId"), turn.get("speakerId"))
            start = sents[0].get("start", 0) or 0
            stamp = f"{int(start // 60000):02d}:{int(start // 1000 % 60):02d}" if start > 1000 else f"{start}"
            body = " ".join(s.get("text", "") for s in sents)
            tags = []
            if names.get(turn.get("speakerId")) is None:
                tags.append("unnamed-speaker")
            out.blocks.append(Block("turn", f"{who}: {body}", f"transcript turn {i + 1} (at {stamp})",
                                    fields={"speaker": who, "start_ms": start, "topic": turn.get("topic")},
                                    tags=tags))

    def _kv(self, doc, out: Parsed):
        flat = flatten(doc)
        deep = [k for k, v in flat.items() if isinstance(v, str) and v.startswith("…(nested deeper")]
        if deep:
            out.notes.append("document nested deeper than 50 levels; the deepest part is cut")
        items = [(k, strip_html(v) if isinstance(v, str) else _scalar_text(v)) for k, v in flat.items()]
        for i in range(0, max(1, len(items)), 60):
            chunk = items[i:i + 60]
            if not chunk:
                break
            out.blocks.append(Block("fields", "\n".join(f"{k}: {v}" for k, v in chunk),
                                    f"keys {i + 1}-{i + len(chunk)}", tags=["deep-nesting"] if deep else []))

    def _salvage(self, text, d: _Decoder, err):
        s = text.lstrip()
        if s.startswith("["):
            start = text.find("[")
            got = []
            try:
                for _off, v in d.elements(text, start):
                    got.append(v)
            except _CutOff:
                pass
            if got:
                return got, (f"file is cut off or broken at line {err.lineno}; kept the {len(got)} "
                             f"complete records before it")
        if s.startswith("{"):
            m = re.search(r'"(\w+)"\s*:\s*\[', text)
            if m:
                got = []
                try:
                    for _off, v in d.elements(text, m.end() - 1):
                        got.append(v)
                except _CutOff:
                    pass
                if got:
                    return {m.group(1): got}, (f"file is cut off or broken at line {err.lineno}; kept the "
                                               f"{len(got)} complete '{m.group(1)}' records before it")
        raise ReadError(f"not valid JSON: {err.msg} at line {err.lineno}")
