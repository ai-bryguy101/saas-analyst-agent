"""Photos, scans and faxes (family "image"): JPEG, PNG, TIFF (all frames).

Each frame is converted to PNG and handed to the image reader
(harness.parse.vision), which returns the exact text and a labeled machine
description. With no image reader set, the frame stays visible as a
"page_unread" block. Tiny images (icons, 1x1 tracking pixels in MMS or mail)
are skipped with a note: they hold no text and would only cost money."""
from __future__ import annotations

import io

from harness.parse.model import Block, Parsed, ReadError
from harness.parse.readers.base import Reader, reader

MIN_SIDE = 32


@reader
class ImageFileReader(Reader):
    name = "image"
    version = 1
    types = ("jpeg", "png", "tiff", "gif", "bmp")
    family = "image"

    def read(self, data, path, ctx):
        try:
            from PIL import Image, ImageOps
        except ImportError as e:  # pillow is a core dependency; say so plainly if missing
            raise ReadError("pillow is not installed") from e
        out = Parsed()
        try:
            im = Image.open(io.BytesIO(data))
            frames = getattr(im, "n_frames", 1)
        except Exception as e:
            raise ReadError(f"not a readable image: {type(e).__name__}: {e}")
        out.blocks.append(Block("image_info", f"Image: {im.format}, {im.size[0]}x{im.size[1]} pixels, "
                                f"{frames} frame{'s' if frames != 1 else ''}, mode {im.mode}.",
                                "file header", fields={"format": im.format, "width": im.size[0],
                                                       "height": im.size[1], "frames": frames}))
        if min(im.size) < MIN_SIDE:
            out.notes.append(f"image is {im.size[0]}x{im.size[1]} pixels: too small to hold text, not read")
            return out
        for i in range(frames):
            im.seek(i)
            page = ImageOps.exif_transpose(im.copy()) if i == 0 else im.copy()
            if page.mode not in ("RGB", "L", "1"):
                page = page.convert("RGB")
            buf = io.BytesIO()
            page.save(buf, format="PNG", optimize=False)
            png = buf.getvalue()
            where = f"page {i + 1}" if frames > 1 else "image"
            if ctx.images is None:
                out.notes.append(f"{where}: no image reader set")
                out.blocks.append(Block("page_unread", "[image not read]", where, fields={"page": i + 1},
                                        tags=["needs-image-reader"]))
                continue
            out.extend(ctx.images.read_page(png, path, i + 1, frames))
        return out
