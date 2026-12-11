"""Parse one file: sniff, pick a reader, read. Nested files (a member of a
zip, a gzip's content, a mail attachment) go back through the same path."""
from __future__ import annotations

import sys
from pathlib import Path

from harness.parse.model import Block, Parsed, ReadError
from harness.parse.readers.base import ReadContext, pick
from harness.parse.sniff import sniff

MAX_DEPTH = 4


def parse_bytes(data: bytes, path: str, ctx: ReadContext) -> tuple[Parsed, str, str, int]:
    """Returns (parsed, sniffed type, reader name, reader version).
    Raises ReadError when no reader takes the file or the reader fails."""
    kind = sniff(data, Path(path).name)
    if kind == "empty":
        return Parsed(notes=["empty file"]), kind, "none", 0
    r = pick(path, data, kind, ctx)
    if r is None:
        raise ReadError(f"no reader for type {kind!r}")
    sub = ReadContext(root=ctx.root, images=ctx.images, depth=ctx.depth)
    sub.route = _router(sub)
    try:
        out = r.read(data, path, sub)
    except ReadError:
        raise
    except RecursionError:
        raise ReadError(f"{r.name}: nesting too deep")
    except Exception as e:  # a reader bug must not stop the run; it is logged
        raise ReadError(f"{r.name}: {type(e).__name__}: {e}") from e
    out.notes = sub.notes + out.notes
    return out, kind, r.name, r.version


def _router(ctx: ReadContext):
    def route(data: bytes, inner_path: str) -> tuple[Parsed, str, str]:
        if ctx.depth + 1 > MAX_DEPTH:
            return Parsed(notes=[f"{inner_path}: nested deeper than {MAX_DEPTH}, skipped"]), "", "none"
        nested = ReadContext(root=ctx.root, images=ctx.images, depth=ctx.depth + 1)
        try:
            p, kind, name, _v = parse_bytes(data, inner_path, nested)
        except ReadError as e:
            return Parsed(notes=[f"{inner_path}: {e}"]), "", "failed"
        return p, kind, name
    return route


def make_context(root: Path, images=None) -> ReadContext:
    ctx = ReadContext(root=root, images=images)
    ctx.route = _router(ctx)
    return ctx


def main(argv: list[str]) -> int:
    """Debug view: python -m harness.parse.engine data/raw/some/file"""
    from harness.paths import repo_root
    import os
    from harness.parse.vision import make_image_reader
    root = repo_root()
    images = make_image_reader(root, os.environ.get("VISION", "standin"))
    for rel in argv:
        data = (root / rel).read_bytes()
        try:
            p, kind, name, ver = parse_bytes(data, rel, make_context(root, images))
        except ReadError as e:
            print(f"{rel}: FAILED {e}")
            continue
        print(f"{rel}: type={kind} reader={name} v{ver} blocks={len(p.blocks)} "
              f"tables={len(p.tables)} rows={sum(len(t.rows) for t in p.tables)}")
        for n in p.notes:
            print("  note:", n)
        for b in p.blocks[:5]:
            print(f"  [{b.kind}] {b.locator} tags={b.tags} {b.text[:160]!r}")
        for t in p.tables[:3]:
            print(f"  table {t.name}: {t.columns[:8]} ... {len(t.rows)} rows; first {t.rows[:1]} at {t.lines[:1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
