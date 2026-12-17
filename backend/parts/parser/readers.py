"""Two parsers. `raw_text` is what the harness did before slot 11 existed;
`own_readers` is spec 003 step 1: one reader per file family, labeled blocks
and table rows. A library parser (Docling, Unstructured) can be added later
as a third part and compared on the same exam."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from harness.registry import Part, register
from harness.types import SourceDoc


@register("parser", "raw_text")
class RawText(Part):
    """First `max_bytes_per_file` bytes decoded as UTF-8: the default, and the
    behaviour of every setup made before the parser slot existed."""

    def read(self, root: Path, rel: str, max_bytes: int) -> SourceDoc:
        raw = (root / rel).read_bytes()[:max_bytes]
        return SourceDoc(rel, raw.decode("utf-8", errors="replace"),
                         {"bytes_read": len(raw), "size": (root / rel).stat().st_size})


@register("parser", "own_readers")
class OwnReaders(Part):
    """Our own readers, one per file family (spec 003): file type from the
    first bytes, labeled blocks with locators, tables kept as rows."""

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        vision: Literal["off", "standin", "haiku"] = "off"   # who reads images and scanned pages
        vision_cap_usd: float = 2.0                            # stop calling the vision model past this

    def __init__(self, settings=None):
        super().__init__(settings)
        self._images = None
        self._root = None
        self.spend = None            # a SpendMeter for paid image reads (ADR-0025); the frame sets it

    def read(self, root: Path, rel: str, max_bytes: int) -> SourceDoc:
        # Whole files: a reader needs the end of a file as much as its start
        # (trailers, totals), so max_bytes does not apply here.
        from harness.parse.engine import make_context, parse_bytes
        from harness.parse.model import ReadError
        from harness.parse.vision import make_image_reader
        if self._root != root:
            self._root = root
            self._images = make_image_reader(root, self.s.vision, self.s.vision_cap_usd, spend=self.spend)
        data = (root / rel).read_bytes()
        try:
            parsed, kind, reader, version = parse_bytes(data, rel, make_context(root, self._images))
        except ReadError as e:
            return SourceDoc(rel, "", {"size": len(data), "error": str(e), "reader": "failed"})
        blocks = [asdict(b) for b in parsed.blocks]
        text = "\n\n".join(b.text for b in parsed.blocks if b.text)
        return SourceDoc(rel, text, {
            "size": len(data), "type": kind, "reader": f"{reader} v{version}",
            "blocks": blocks, "tables": [{"name": t.name, "columns": t.columns, "rows": len(t.rows)}
                                         for t in parsed.tables],
            "notes": parsed.notes, "cost_usd": parsed.cost_usd})
