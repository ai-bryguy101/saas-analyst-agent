"""QuickBooks IIF (Intuit Interchange Format) files.

Tab-delimited. A header line starting with "!" names the columns of one
record type (!ACCNT, !CUST, !TRNS, !SPL, !ENDTRNS, ...). A transaction is a
TRNS line, its SPL lines, then ENDTRNS.

Output:
  * one Table per record type (ACCNT, CUST, TRNS, SPL, ...); TRNS and SPL rows
    carry `_trns_no` (the transaction's number in the file) to link them.
    Amounts keep the file's text; income splits are negative in IIF.
  * one record Block per transaction (TRNS + its SPL lines).
  * a table_summary Block.
Dates are M/D/YY: the raw text is kept and DATE_ISO is added (YY < 70 -> 20YY)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from harness.parse.readers.base import Block, Parsed, ReadError, Reader, Table, reader
from harness.parse.textcodec import decode


def iif_date(s: str) -> str | None:
    """'1/3/12' -> '2012-01-03'; '12/31/2013' -> '2013-12-31'."""
    parts = s.strip().split("/")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    m, d, y = (int(p) for p in parts)
    if len(parts[2]) <= 2:
        y += 2000 if y < 70 else 1900
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def _dec(s) -> Decimal | None:
    try:
        return Decimal(str(s).replace(",", "")) if s not in (None, "") else None
    except InvalidOperation:
        return None


@reader
class IifReader(Reader):
    name = "quickbooks_iif"
    version = 1
    types = ("iif",)
    family = "legacy"

    def read(self, data, path, ctx):
        text, enc, notes = decode(data)
        out = Parsed(notes=list(notes))
        headers: dict[str, list[str]] = {}
        tables: dict[str, Table] = {}
        trns_no = 0
        current: dict | None = None             # the open transaction
        n_unbalanced = 0
        n_bad_dates = 0
        n_orphans = 0
        n_unterminated = 0

        def table_for(rt: str) -> Table:
            if rt not in tables:
                cols = list(headers.get(rt, []))
                if rt in ("TRNS", "SPL"):
                    cols = ["_trns_no"] + cols
                if "DATE" in headers.get(rt, []):
                    cols.append("DATE_ISO")
                tables[rt] = Table(rt, cols)
            return tables[rt]

        def close(txn: dict, end_line: int | None):
            nonlocal n_unbalanced
            amounts = [_dec(r.get("AMOUNT")) for r in [txn["trns"]] + txn["spl"]]
            bal = sum(a for a in amounts if a is not None) if amounts else Decimal(0)
            tags = []
            if bal != 0:
                tags.append("unbalanced")
                n_unbalanced += 1
            if end_line is None:
                tags.append("no-endtrns")
            t = txn["trns"]
            if str(t.get("MEMO", "")).upper().startswith("VOID") or any(
                    str(s.get("MEMO", "")).upper() == "VOID" for s in txn["spl"]):
                tags.append("void")
            head = (f"Transaction {txn['no']}: {t.get('TRNSTYPE', '')} {t.get('DATE', '')}"
                    + (f" ({t['DATE_ISO']})" if t.get("DATE_ISO") else "")
                    + (f" {t.get('NAME')}" if t.get("NAME") else "")
                    + (f" doc {t.get('DOCNUM')}" if t.get("DOCNUM") else ""))
            lines = [head, "TRNS | " + " | ".join(f"{k}: {v}" for k, v in t.items()
                                                    if v not in (None, "") and k not in ("DATE_ISO",))]
            for s in txn["spl"]:
                lines.append("SPL | " + " | ".join(f"{k}: {v}" for k, v in s.items()
                                                   if v not in (None, "") and k not in ("DATE_ISO",)))
            last = end_line if end_line is not None else txn["lines"][-1]
            loc = f"lines {txn['lines'][0]}-{last}"
            out.blocks.append(Block("record", "\n".join(lines), loc,
                                    fields={"trns_no": txn["no"], "trns": t, "splits": txn["spl"],
                                            "balance": str(bal)}, tags=tags))

        for ln_no, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            cells = line.split("\t")
            rt = cells[0].strip()
            if rt.startswith("!"):
                headers[rt[1:]] = [c.strip() for c in cells[1:]]
                continue
            if rt == "ENDTRNS":
                if current is None:
                    n_orphans += 1
                else:
                    close(current, ln_no)
                    current = None
                continue
            cols = headers.get(rt)
            if cols is None:
                cols = [f"col{i}" for i in range(1, len(cells))]
                headers[rt] = cols
                out.notes.append(f"line {ln_no}: record type {rt!r} has no ! header line; columns numbered")
            vals = cells[1:]
            if len(vals) > len(cols):
                out.notes.append(f"line {ln_no}: {len(vals) - len(cols)} extra fields on a {rt} line kept as extra columns")
                cols = cols + [f"extra{i}" for i in range(len(vals) - len(cols))]
                headers[rt] = cols
            rec = {c: (vals[i] if i < len(vals) else "") for i, c in enumerate(cols)}
            if "DATE" in rec:
                iso = iif_date(rec["DATE"])
                rec["DATE_ISO"] = iso
                if iso is None and rec["DATE"]:
                    n_bad_dates += 1
            if rt == "TRNS":
                if current is not None:
                    n_unterminated += 1
                    close(current, None)
                trns_no += 1
                current = {"no": trns_no, "trns": rec, "spl": [], "lines": [ln_no]}
                row = {"_trns_no": trns_no, **rec}
            elif rt == "SPL":
                if current is None:
                    n_orphans += 1
                    row = {"_trns_no": None, **rec}
                else:
                    current["spl"].append(rec)
                    current["lines"].append(ln_no)
                    row = {"_trns_no": current["no"], **rec}
            else:
                row = rec
            t = table_for(rt)
            for k in row:
                if k not in t.columns:            # a header grew (extra fields): widen the table
                    t.columns.append(k)
                    for r in t.rows:
                        r.append(None)
            t.add([row.get(c) for c in t.columns], f"line {ln_no}")
        if current is not None:
            n_unterminated += 1
            close(current, None)
        if n_unterminated:
            out.notes.append(f"{n_unterminated} transactions not closed by ENDTRNS")
        if n_orphans:
            out.notes.append(f"{n_orphans} SPL/ENDTRNS lines outside a transaction")
        if n_unbalanced:
            out.notes.append(f"{n_unbalanced} transactions whose TRNS and SPL amounts do not sum to zero")
        if n_bad_dates:
            out.notes.append(f"{n_bad_dates} dates not in M/D/YY form (DATE_ISO left empty)")
        if not tables:
            raise ReadError("iif: no records")
        order = [k for k in ("TRNS", "SPL") if k in tables] + [k for k in tables if k not in ("TRNS", "SPL")]
        out.tables = [tables[k] for k in order]
        types: dict[str, int] = {}
        if "TRNS" in tables:
            ci = tables["TRNS"].columns.index("TRNSTYPE") if "TRNSTYPE" in tables["TRNS"].columns else None
            if ci is not None:
                for r in tables["TRNS"].rows:
                    types[r[ci]] = types.get(r[ci], 0) + 1
        summ = [f"{Path(path).name}: QuickBooks IIF export ({enc}), {trns_no} transactions."]
        for k in order:
            summ.append(f"Table {k}: {len(tables[k].rows)} rows, columns {', '.join(tables[k].columns)}")
        if types:
            summ.append("Transaction types: " + ", ".join(f"{k} {v}" for k, v in sorted(types.items())))
        summ.append("Conventions: dates M/D/YY (DATE_ISO added); income (SPL) amounts are negative; "
                    "the TRNS line repeats the total of its SPL lines; _trns_no links SPL to TRNS.")
        if n_unbalanced:
            summ.append(f"Quirk: {n_unbalanced} unbalanced transactions")
        out.blocks.insert(0, Block("table_summary", "\n".join(summ), "file",
                                   fields={"transactions": trns_no, "tables": order, "types": types}))
        return out
