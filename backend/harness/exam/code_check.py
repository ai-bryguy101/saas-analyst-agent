"""Code checks for exact facts (O2). Every required value in the answer key
must appear in the answer: numbers within a small tolerance, dates in any
common format, names and IDs as text. Values whose key marks them as the
trap or the stale figure (naive, decoy, stale, old, draft, ...) are optional,
because a good answer may or may not mention the wrong number it avoided.
Booleans are left to Bryan's mark."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

OPTIONAL_KEY = re.compile(r"naive|decoy|stale|old|draft|board_figure|v1_|wrong|"
                          r"line_styles|part1_only", re.I)
NUM = re.compile(
    r"(?<![\w.])[$€£]?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"\s?(?P<suf>k|m|bn|b|million|billion|thousand)?\b", re.I)
MULT = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6,
        "b": 1e9, "bn": 1e9, "billion": 1e9}


@dataclass
class CodeCheck:
    passed: bool
    found: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def numbers_in(text: str) -> list[float]:
    """Every number in the text, as a positive value ($1,234.50, 30.4M, 12%)."""
    out = []
    for m in NUM.finditer(text):
        v = float(m.group("num").replace(",", ""))
        if m.group("suf"):
            v *= MULT[m.group("suf").lower()]
        out.append(v)
    return out


def number_found(expected: float, nums: list[float]) -> bool:
    """Sign is ignored: "-57,800" and "down $57,800" both count."""
    expected = abs(expected)
    for n in nums:
        if float(expected).is_integer() and abs(expected) < 1000:
            if n == expected:
                return True
        elif expected == 0:
            if n == 0:
                return True
        elif abs(n - expected) / abs(expected) <= 0.005:
            return True
    return False


def _date_forms(d: dt.date) -> list[str]:
    mon, mo = d.strftime("%B"), d.strftime("%b")
    day = str(d.day)
    return [d.isoformat(), f"{mon} {day}, {d.year}", f"{mon} {day} {d.year}",
            f"{mo} {day}, {d.year}", f"{mo} {day} {d.year}", f"{mo}. {day}, {d.year}",
            f"{day} {mon} {d.year}", f"{day} {mo} {d.year}",
            f"{d.month}/{d.day}/{d.year}", f"{d.month:02d}/{d.day:02d}/{d.year}"]


def _time_forms(t: dt.time) -> list[str]:
    h12 = t.hour % 12 or 12
    ap = "AM" if t.hour < 12 else "PM"
    return [f"{t.hour:02d}:{t.minute:02d}", f"{t.hour}:{t.minute:02d}",
            f"{h12}:{t.minute:02d} {ap}", f"{h12}:{t.minute:02d}{ap}",
            f"{h12}:{t.minute:02d} {ap.lower()}", f"{h12}:{t.minute:02d}{ap.lower()}"]


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("’", "'")).strip().lower()


def value_found(v, text: str, nums: list[float]) -> bool:
    if isinstance(v, bool):
        raise TypeError("bool")
    if isinstance(v, (int, float)):
        return number_found(float(v), nums)
    s = str(v)
    low = norm(text)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?", s):
        stamp = dt.datetime.fromisoformat(s)
        return (any(norm(f) in low for f in _date_forms(stamp.date()))
                and any(norm(f) in low for f in _time_forms(stamp.time())))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return any(norm(f) in low for f in _date_forms(dt.date.fromisoformat(s)))
    return norm(s) in low


def leaves(values, key: str = "") -> list[tuple[str, object]]:
    if isinstance(values, dict):
        return [x for k, v in values.items() for x in leaves(v, f"{key}.{k}" if key else str(k))]
    if isinstance(values, list):
        return [x for i, v in enumerate(values) for x in leaves(v, f"{key}[{i}]")]
    return [(key, values)]


def check(values, text: str) -> CodeCheck:
    nums = numbers_in(text)
    r = CodeCheck(passed=True)
    for key, v in leaves(values):
        label = f"{key}={v}"
        if isinstance(v, bool) or v is None:
            r.skipped.append(label)
            continue
        if OPTIONAL_KEY.search(key):
            (r.found if value_found(v, text, nums) else r.skipped).append(label)
            continue
        if value_found(v, text, nums):
            r.found.append(label)
        else:
            r.missing.append(label)
            r.passed = False
    return r
