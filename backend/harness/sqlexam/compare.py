"""Compare the rows the model's SQL returned with the correct rows.

The rule, in plain words:
  * The row COUNT must be the same.
  * Row ORDER does not matter, unless the question says it does (ordered).
  * Column NAMES do not matter. Column ORDER does not matter.
  * EXTRA columns are allowed (the model may add a name next to an id), but
    every correct column must be found among the model's columns.
  * Numbers match within a tolerance: |a - b| <= abs OR <= rel * |b|.
    Default abs 0.01, rel 0.0001. So $51,919,585.21 matches ...585.214.
  * Dates and times compare as ISO text (2023-12-01). Text compares exactly,
    after trimming spaces at the ends. NULL matches only NULL.

This is "execution accuracy" as the Spider and BIRD text-to-SQL tests use it,
made a little more forgiving about column order and extra columns."""
from __future__ import annotations

import datetime as dt
import itertools
from dataclasses import dataclass, field
from decimal import Decimal

DEFAULT_TOL = {"abs": 0.01, "rel": 0.0001}


def normalize(v):
    """Turn a database value into a plain JSON-friendly value."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float, Decimal)):
        f = float(v)
        return int(f) if f.is_integer() and abs(f) < 2 ** 53 else f
    if isinstance(v, dt.datetime):
        return v.isoformat()
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return [normalize(x) for x in v]
    return str(v).strip()


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.replace(",", ""))
        except ValueError:
            return None
    return None


def values_match(got, want, tol: dict) -> bool:
    if want is None or got is None:
        return got is None and want is None
    wn, gn = _num(want), _num(got)
    if wn is not None and gn is not None and not isinstance(want, str):
        return abs(gn - wn) <= tol["abs"] or abs(gn - wn) <= tol["rel"] * abs(wn)
    if isinstance(want, str) and isinstance(got, str):
        if want[:10] == got[:10] and len(want) == 10 and len(got) > 10 and got[10] == "T" \
                and got[11:19] == "00:00:00":
            return True                         # a date compared with midnight on that date
        return got.strip() == want.strip()
    return normalize(got) == normalize(want)


@dataclass
class Verdict:
    right: bool
    why: str
    mapping: list[int] = field(default_factory=list)   # correct column i -> model column mapping[i]


def _rows_match(got: list[list], want: list[list], cols: tuple[int, ...], ordered: bool, tol: dict) -> bool:
    proj = [[r[c] for c in cols] for r in got]
    if ordered:
        return all(all(values_match(g, w, tol) for g, w in zip(pg, pw)) for pg, pw in zip(proj, want))
    # order-free: find a one-to-one pairing of rows (small bipartite matching)
    n = len(want)
    ok = [[all(values_match(g, w, tol) for g, w in zip(proj[i], want[j])) for j in range(n)] for i in range(n)]
    match_of_want = [-1] * n

    def augment(i, seen):
        for j in range(n):
            if ok[i][j] and not seen[j]:
                seen[j] = True
                if match_of_want[j] == -1 or augment(match_of_want[j], seen):
                    match_of_want[j] = i
                    return True
        return False

    return all(augment(i, [False] * n) for i in range(n))


def compare(got: list[list], want: list[list], ordered: bool = False, tol: dict | None = None) -> Verdict:
    tol = {**DEFAULT_TOL, **(tol or {})}
    if len(got) != len(want):
        return Verdict(False, f"returned {len(got)} row(s), the correct answer has {len(want)}")
    if not want:
        return Verdict(True, "both empty")
    wcols, gcols = len(want[0]), len(got[0])
    if gcols < wcols:
        return Verdict(False, f"returned {gcols} column(s), the correct answer needs {wcols}")
    # Try the model's columns in their own order first, then every other
    # way to line them up. Exam answers have at most 3 columns, so this is small.
    tried = 0
    for cols in itertools.permutations(range(gcols), wcols):
        tried += 1
        if tried > 5000:
            break
        if _rows_match(got, want, cols, ordered, tol):
            return Verdict(True, "rows match", list(cols))
    return Verdict(False, "values differ" + (" (or the order differs)" if ordered else ""))
