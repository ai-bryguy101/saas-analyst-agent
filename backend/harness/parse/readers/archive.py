"""Archives: zip files and gzip streams. Neither has text of its own; each
member goes back through the router (sniff -> reader), so a CSV in a zip
reads exactly like a CSV on disk. Nesting (a zip in a zip) is limited by the
engine's depth check.

zip: one "listing" block names every member (size, date) so a search for a
file name finds the archive. Members are routed as "<path>::<member>" and
merged with the prefix "<member>: " (locators read "inner.csv: line 12").
Directories and macOS resource forks (__MACOSX/, ._*) are skipped; Windows
thumbnail caches (Thumbs.db) and .DS_Store too, with a note. Members over
50 MB uncompressed (zip bomb guard) and encrypted members are noted, not read.

gzip: concatenated members are joined; output stops at 300 MB. A truncated
or corrupt stream keeps what decompressed, with a note. The content is routed
as "<path>::<name without .gz>" and merged WITHOUT a prefix: the content is
the file."""
from __future__ import annotations

import io
import zipfile
import zlib
from datetime import datetime
from pathlib import PurePosixPath

from harness.parse.model import Block, Parsed, ReadError
from harness.parse.readers.base import Reader, reader

ZIP_MEMBER_MAX = 50 * 1024 * 1024
ZIP_TOTAL_MAX = 1024 * 1024 * 1024
GZIP_MAX = 300 * 1024 * 1024
JUNK = {"thumbs.db", ".ds_store", "ehthumbs.db"}


def _route(ctx, data: bytes, inner: str):
    if ctx is None or getattr(ctx, "route", None) is None:
        return Parsed(notes=[f"{inner}: not read (no router)"]), "", "none"
    return ctx.route(data, inner)


@reader
class ZipReader(Reader):
    name = "zip_archive"
    version = 1
    types = ("zip",)
    family = "archive"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
            infos = zf.infolist()
        except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError) as e:
            raise ReadError(f"zip: not readable ({e})")
        out = Parsed()
        listing = []
        total = 0
        for info in infos:
            name = info.filename
            parts = PurePosixPath(name).parts
            if info.is_dir():
                continue
            try:
                when = datetime(*info.date_time).strftime("%Y-%m-%d %H:%M")
            except (ValueError, TypeError):
                when = ""
            enc = bool(info.flag_bits & 0x1)
            listing.append(f"{name}  {info.file_size} bytes  {when}" + ("  (encrypted)" if enc else ""))
            base = parts[-1] if parts else name
            if "__MACOSX" in parts or base.startswith("._"):
                continue
            if base.lower() in JUNK:
                out.notes.append(f"{name}: skipped (operating system thumbnail/metadata file)")
                continue
            if enc:
                out.notes.append(f"{name}: encrypted member, not read")
                continue
            if info.file_size > ZIP_MEMBER_MAX:
                out.notes.append(f"{name}: {info.file_size} bytes uncompressed, over the 50 MB limit; skipped")
                continue
            if total + info.file_size > ZIP_TOTAL_MAX:
                out.notes.append(f"{name}: archive passed 1 GB uncompressed; remaining members skipped")
                break
            try:
                with zf.open(info) as fh:
                    body = fh.read(ZIP_MEMBER_MAX + 1)
            except RuntimeError as e:          # encrypted without the flag
                out.notes.append(f"{name}: not read ({e})")
                continue
            except (zipfile.BadZipFile, zlib.error, OSError, EOFError, NotImplementedError) as e:
                out.notes.append(f"{name}: corrupt member, not read ({type(e).__name__}: {e})")
                continue
            if len(body) > ZIP_MEMBER_MAX:
                out.notes.append(f"{name}: expands past the 50 MB limit (header said {info.file_size}); skipped")
                continue
            total += len(body)
            res, _kind, _rname = _route(ctx, body, f"{path}::{name}")
            out.extend(res, prefix=f"{name}: ")
        out.blocks.insert(0, Block("listing", f"Zip archive with {len(listing)} files:\n" + "\n".join(listing),
                                   "archive listing", fields={"members": len(listing)}))
        return out


def gunzip(data: bytes, limit: int = GZIP_MAX) -> tuple[bytes, list[str], int]:
    """(content, notes, members). Joins concatenated members; keeps what
    decompressed before a cut or an error."""
    notes: list[str] = []
    chunks: list[bytes] = []
    size = 0
    members = 0
    pos = 0
    step = 1 << 20
    while pos < len(data):
        if data[pos:pos + 2] != b"\x1f\x8b":
            if data[pos:].strip(b"\x00"):
                notes.append(f"{len(data) - pos} bytes of trailing data after gzip member {members} ignored")
            break
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        members += 1
        i = pos
        try:
            while i < len(data) and not d.eof and size <= limit:
                chunk = data[i:i + step]
                i += step
                while chunk and size <= limit:
                    piece = d.decompress(chunk, limit - size + 1)
                    chunks.append(piece)
                    size += len(piece)
                    if d.eof:
                        break
                    chunk = d.unconsumed_tail
        except zlib.error as e:
            notes.append(f"gzip member {members} is corrupt ({e}); kept the {size} bytes before the error")
            break
        if size > limit:
            notes.append(f"decompressed content passes {limit / 1048576:g} MB; cut there")
            break
        if not d.eof:
            notes.append(f"gzip stream is truncated; kept the {size} bytes that decompressed")
            break
        pos = min(i, len(data)) - len(d.unused_data)
    if members > 1:
        notes.append(f"{members} concatenated gzip members joined")
    out = b"".join(chunks)
    return out[:limit], notes, members


def gzip_name(path: str, data: bytes) -> str:
    base = PurePosixPath(path.split("::")[-1]).name
    low = base.lower()
    if low.endswith(".gz"):
        return base[:-3]
    if low.endswith(".tgz"):
        return base[:-4] + ".tar"
    # FNAME from the header when the file was renamed
    if len(data) > 10 and data[3] & 0x08:
        i = 10
        if data[3] & 0x04:
            i += 2 + int.from_bytes(data[10:12], "little")
        j = data.find(b"\x00", i)
        if j > i:
            return data[i:j].decode("latin-1")
    return base + ".out"


@reader
class GzipReader(Reader):
    name = "gzip_stream"
    # 2: the file inside is read again when its own reader changes (the log
    # reader's version 2, spec 004); a version bump here makes that happen.
    version = 2
    types = ("gzip",)
    family = "archive"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        content, notes, members = gunzip(data)
        if not content:
            raise ReadError("gzip: nothing decompressed" + (f" ({notes[0]})" if notes else ""))
        inner = gzip_name(path, data)
        res, _kind, _rname = _route(ctx, content, f"{path}::{inner}")
        out = Parsed(notes=list(notes))
        out.extend(res)
        if any("truncated" in n or "corrupt" in n or "cut there" in n for n in notes):
            for t in out.tables:
                t.tags.append("gzip-incomplete")
            for b in out.blocks:
                b.tags.append("gzip-incomplete")
        return out
