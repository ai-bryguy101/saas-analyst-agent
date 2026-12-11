"""Spot-check page (spec 003): each file beside the blocks and rows it became.

One sample file per reader, plus the trap files named in SAMPLES. Open the
page in a browser and compare the left side (the raw file) with the right
side (what the parser kept)."""
from __future__ import annotations

import base64
import html
import io
import json
from pathlib import Path

from harness.parse.store import ParseStore, q

SAMPLES = [
    "data/raw/fax_server/inbound/FAX_20200706_103315_TRICOPW.tif",
    "data/raw/integrations/edi/850_10016_20200512.edi",
    "data/raw/legal_contracts/scanned/Calloway_MSA_2013_signed.pdf",
    "data/raw/crm_salesforce_export_2026-10/Task.csv",
]
MAX_BLOCKS = 25
MAX_ROWS = 6
RAW_BYTES = 2500


def _raw_view(root: Path, path: str, sniffed: str) -> str:
    p = root / path
    data = p.read_bytes()
    if sniffed in ("jpeg", "png", "tiff", "gif", "bmp"):
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(data))
            im.seek(0)
            im = im.convert("L")
            im.thumbnail((420, 560))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=70)
            return f'<img alt="first page of {html.escape(path)}" src="data:image/jpeg;base64,{base64.b64encode(buf.getvalue()).decode()}">'
        except Exception as e:  # noqa: BLE001 - a preview failure must not stop the page
            return f"<p>(no preview: {html.escape(str(e))})</p>"
    if sniffed in ("pdf",):
        try:
            import pypdfium2 as pdfium
            page = pdfium.PdfDocument(data)[0]
            im = page.render(scale=0.8).to_pil().convert("L")
            im.thumbnail((420, 560))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=70)
            return f'<img alt="first page of {html.escape(path)}" src="data:image/jpeg;base64,{base64.b64encode(buf.getvalue()).decode()}">'
        except Exception:  # noqa: BLE001
            pass
    head = data[:RAW_BYTES]
    if sniffed == "gzip":
        import gzip
        try:
            head = gzip.decompress(data)[:RAW_BYTES]
        except Exception:  # noqa: BLE001
            pass
    text = head.decode("utf-8", "replace")
    printable = sum(c.isprintable() or c in "\r\n\t" for c in text) / max(1, len(text))
    if printable < 0.85:
        hexed = " ".join(f"{b:02x}" for b in head[:480])
        return f"<p class=meta>binary file, {len(data):,} bytes; first bytes:</p><pre>{hexed}</pre>"
    more = f"\n... ({len(data):,} bytes in all)" if len(data) > RAW_BYTES else ""
    return f"<pre>{html.escape(text)}{more}</pre>"


def _parsed_view(store: ParseStore, path: str) -> str:
    out = []
    blocks = store.db.execute(
        "SELECT kind, locator, text, tags FROM blocks WHERE path=? ORDER BY seq LIMIT ?",
        (path, MAX_BLOCKS)).fetchall()
    total = store.db.execute("SELECT count(*) FROM blocks WHERE path=?", (path,)).fetchone()[0]
    for kind, loc, text, tags in blocks:
        t = text if len(text) < 600 else text[:600] + " ..."
        tag = f' <span class=tag>{html.escape(", ".join(json.loads(tags)))}</span>' if tags else ""
        out.append(f'<div class=block><div class=meta><b>{html.escape(kind)}</b> · {html.escape(loc)}{tag}</div>'
                   f"<pre>{html.escape(t)}</pre></div>")
    if total > MAX_BLOCKS:
        out.append(f"<p class=meta>... {total - MAX_BLOCKS:,} more blocks</p>")
    for name, source, cols, rows in store.db.execute(
            "SELECT table_name, source_table, columns, rows FROM tables_index WHERE path=?", (path,)):
        cols = json.loads(cols)
        shown = cols[:8]
        head = "".join(f"<th>{html.escape(c)}</th>" for c in ["source_line", *shown])
        body = []
        for r in store.db.execute(f"SELECT * FROM {q(name)} LIMIT {MAX_ROWS}"):
            cells = [r[1], *r[2:2 + len(shown)]]
            body.append("<tr>" + "".join(
                f"<td>{html.escape(str(v)[:60]) if v is not None else ''}</td>" for v in cells) + "</tr>")
        extra = f", {len(cols) - len(shown)} more columns" if len(cols) > len(shown) else ""
        out.append(f'<div class=block><div class=meta><b>table</b> {html.escape(source)} · {rows:,} rows'
                   f"{extra} · stored as {html.escape(name)}</div>"
                   f"<table><tr>{head}</tr>{''.join(body)}</table></div>")
    return "".join(out) or "<p class=meta>(nothing kept)</p>"


def write(store: ParseStore, root: Path, out: Path) -> Path:
    picks: dict[str, tuple] = {}
    for path, reader, sniffed, status in store.db.execute(
            "SELECT path, reader, sniffed, status FROM files ORDER BY path"):
        if reader not in picks and status == "parsed":
            picks[reader] = (path, reader, sniffed, status)
    for path in SAMPLES:
        r = store.db.execute("SELECT path, reader, sniffed, status FROM files WHERE path=?", (path,)).fetchone()
        if r:
            picks[f"sample:{path}"] = r
    flags = {r[0]: r[1:] for r in store.db.execute(
        "SELECT path, read_value, records_value, verdict FROM code_checks WHERE verdict LIKE 'differs%'")}
    sections = []
    for key in sorted(picks, key=lambda k: (k.startswith("sample:"), picks[k][1], k)):
        path, reader, sniffed, status = picks[key]
        note = ""
        if path in flags:
            a, b, v = flags[path]
            note = (f'<p class=flag>Code check: the image text says {html.escape(a)}, the records say '
                    f"{html.escape(b)} ({html.escape(v)}).</p>")
        sections.append(
            f'<section><h2>{html.escape(path.removeprefix("data/raw/"))}</h2>'
            f'<p class=meta>reader <b>{html.escape(reader)}</b> · type {html.escape(sniffed or "?")}</p>{note}'
            f'<div class=pair><div class=side><h3>The file</h3>{_raw_view(root, path, sniffed)}</div>'
            f'<div class=side><h3>What the parser kept</h3>{_parsed_view(store, path)}</div></div></section>')
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"""<!DOCTYPE html><html lang=en><head><meta charset=utf-8>
<title>Parse spot check</title><style>
body{{font:14px/1.45 system-ui,sans-serif;margin:24px;color:#1d1d1f;background:#fafafa}}
section{{background:#fff;border:1px solid #ddd;border-radius:8px;padding:12px 16px;margin:0 0 18px}}
h2{{font-size:16px;margin:0 0 4px;word-break:break-all}} h3{{font-size:13px;margin:0 0 6px;color:#555}}
.pair{{display:grid;grid-template-columns:1fr 1fr;gap:16px}} .side{{min-width:0}}
pre{{white-space:pre-wrap;word-break:break-word;font:12px/1.4 ui-monospace,monospace;background:#f4f4f6;
padding:8px;border-radius:6px;margin:0;max-height:420px;overflow:auto}}
.block{{margin:0 0 8px}} .meta{{color:#666;font-size:12px;margin:2px 0}}
.tag{{background:#eef;border-radius:4px;padding:0 4px}} .flag{{background:#fff4d6;padding:6px 8px;border-radius:6px}}
table{{border-collapse:collapse;font-size:11px;display:block;overflow:auto}} td,th{{border:1px solid #ddd;padding:2px 4px;white-space:nowrap}}
img{{max-width:100%;border:1px solid #ccc}}
</style></head><body><h1>Parse spot check</h1>
<p>One file per reader ({len([k for k in picks if not k.startswith("sample:")])} readers), plus {len(SAMPLES)} trap files at the end.
Left: the raw file. Right: the labeled blocks and table rows the parser kept.</p>
{''.join(sections)}</body></html>""")
    return out
