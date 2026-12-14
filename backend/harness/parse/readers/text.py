"""Plain text, Markdown, code-like text, logs and unknown binaries (family "text").

- Text: decoded with textcodec (BOMs, cp1252, mixed lines, mojibake).
  Form feeds split print-to-file pages ("page N"). Markdown splits at
  headings ("section 'Title'"). Everything else is cut into blocks of about
  60 lines that break at blank lines.
- Logs: blocks of about 100 lines, with the first and last timestamp as
  written (no time zone is guessed: old app logs are US/Central without an
  offset, see CATALOG.md).
- Unknown binary: the printable strings only, tagged, so nothing is silently
  dropped and the coverage report shows the file as "strings only"."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from harness.parse.model import Block, Parsed, ReadError
from harness.parse.readers.base import Reader, line_blocks, reader
from harness.parse.readers.logs import read_log
from harness.parse.textcodec import decode

CODE_EXT = {".tf", ".yaml", ".yml", ".ini", ".properties", ".dot", ".jcl", ".cpy", ".sql",
            ".proto", ".css", ".json5", ".toml", ".sh", ".py", ".cfg", ".conf", ".xsd"}
_MD_HEAD = re.compile(r"^(#{1,6})\s+(.*\S)\s*#*\s*$")


def _ext(path: str) -> str:
    name = PurePosixPath(path.split("::")[-1]).name.lower()
    if name == "dockerfile":
        return ".dockerfile"
    return PurePosixPath(name).suffix


def _tags_for(path: str) -> list[str]:
    low = path.lower()
    tags = []
    if low.endswith(".ocr.txt"):
        tags.append("ocr-sidecar")       # someone else's OCR: expect O-for-0 errors
    return tags


def markdown_sections(text: str, tags: list[str]) -> list[Block]:
    out: list[Block] = []
    lines = text.splitlines()
    start, title, level = 0, "", 0
    in_code = False

    def flush(end: int):
        body = "\n".join(lines[start:end]).strip()
        if body:
            loc = f"section '{title}' (lines {start + 1}-{end})" if title else f"lines {start + 1}-{end}"
            for i in range(0, len(body), 3000):
                part = body[i:i + 3000]
                out.append(Block("section", part, loc if i == 0 else f"{loc} part {i // 3000 + 1}",
                                 fields={"heading": title, "level": level} if title else {},
                                 tags=list(tags)))
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith("```"):
            in_code = not in_code
        m = None if in_code else _MD_HEAD.match(ln)
        if m:
            flush(i)
            start, title, level = i, m.group(2), len(m.group(1))
    flush(len(lines))
    return out


@reader
class TextReader(Reader):
    name = "text"
    version = 1
    types = ("text",)
    family = "text"

    def read(self, data, path, ctx):
        text, enc, notes = decode(data)
        out = Parsed(notes=list(notes))
        tags = _tags_for(path)
        ext = _ext(path)
        if enc not in ("utf-8", "ascii"):
            tags = tags + [f"encoding-{enc}"]
        if "\f" in text:
            pages = text.split("\f")
            line = 1
            for i, pg in enumerate(pages, 1):
                if pg.strip():
                    out.blocks.append(Block("page", pg.strip("\n"), f"page {i} (from line {line})",
                                            tags=list(tags)))
                line += pg.count("\n")
            return out
        if ext in (".md", ".markdown"):
            out.blocks = markdown_sections(text, tags)
            return out
        kind = "code" if ext in CODE_EXT or ext == ".dockerfile" else "lines"
        out.blocks = line_blocks(text, kind=kind, size=60, tags=tags)
        return out


_TS = re.compile(r"^\[?(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?)|"
                 r"^([A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d)|"
                 r"^\S+ - \S+ \[([^\]]+)\]")


def _stamp(line: str) -> str | None:
    m = _TS.match(line)
    if not m:
        return None
    return next(g for g in m.groups() if g)


@reader
class LogReader(Reader):
    """Version 2 (spec 004, ADR-0022): a log of a known family (web access,
    log4j, syslog) becomes SQL rows plus daily summary cards (readers/logs.py).
    Any other log is cut into 100-line text blocks, as in version 1."""
    name = "log"
    version = 2
    types = ("log",)
    family = "text"
    LINES = 100

    def read(self, data, path, ctx):
        text, enc, notes = decode(data)
        rows = read_log(text, path)
        if rows is not None:
            rows.notes = list(notes) + rows.notes
            return rows
        out = Parsed(notes=list(notes))
        lines = text.splitlines()
        header: list[str] = []
        i = 0
        while i < len(lines) and lines[i].startswith("#"):
            header.append(lines[i])
            i += 1
        if header:
            out.blocks.append(Block("log_header", "\n".join(header), f"lines 1-{i}"))
        while i < len(lines):
            j = min(len(lines), i + self.LINES)
            chunk = lines[i:j]
            if any(x.strip() for x in chunk):
                stamps = [s for s in (_stamp(x) for x in chunk) if s]
                fields = {"first_time": stamps[0], "last_time": stamps[-1]} if stamps else {}
                levels = sorted({m.group(1) for x in chunk
                                 for m in [re.search(r"\b(ERROR|FATAL|WARN|SEVERE)\b", x)] if m})
                out.blocks.append(Block("log", "\n".join(chunk), f"lines {i + 1}-{j}",
                                        fields=fields, tags=[lv.lower() for lv in levels]))
            i = j
        return out


_STRINGS = re.compile(rb"[\x20-\x7e]{6,}")


@reader
class BinaryStrings(Reader):
    """Last resort for bytes no reader understands: keep the printable runs."""
    name = "binary_strings"
    version = 1
    types = ("binary", "ole", "doc", "xlsb", "encrypted_office")
    family = "binary"

    def read(self, data, path, ctx):
        if data.startswith(b"\xd0\xcf\x11\xe0") and "EncryptedPackage".encode("utf-16-le") in data[:200000]:
            raise ReadError("password-protected Office file: cannot be read without the password")
        runs = [m.group().decode("ascii") for m in _STRINGS.finditer(data[:5_000_000])]
        out = Parsed(notes=[f"no reader understands this format; kept {len(runs)} printable strings only"])
        text = "\n".join(runs)
        if text.strip():
            out.blocks = line_blocks(text, kind="strings", size=200, tags=["binary-strings"])
            for b in out.blocks:
                b.locator = "strings " + b.locator.split(" ", 1)[1]
        return out
