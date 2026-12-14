"""Log lines -> SQL rows, one table per log family (spec 004, ADR-0022).

A log is a table written one row per line. So the log reader no longer cuts
logs into 100-line text blocks. It matches each line against the pattern of
its log family and writes one SQL row per line, with the line number:

    family       pattern (the format, not our data)        columns
    web_access   NCSA combined (nginx / Apache)             client_ip ... status, bytes, duration_s
    app_log      log4j "%d %-5p [%t] %c - %m"               ts, level, thread, logger, req_id, message
    syslog       RFC 3164 "Mmm dd hh:mm:ss host proc: ..."  ts, host, process, tag, KEY=VALUE pairs

How a file is read:
  1. Lines that start with "#" at the top are a header (kept as a text block;
     "host=..." in it also fills the host column).
  2. The family is the pattern that most of the first 200 lines match (at
     least 80%). No family: the old text blocks (nothing changes).
  3. A line that starts with white space, "at ", "Caused by" or "..." is the
     next line of a stack trace: it joins the message of the row above, and
     that row's source_line becomes a range ("120-134").
  4. Any other line that matches no pattern stays a text block ("log" kind,
     tag "unmatched"), so nothing is lost and the coverage report counts it.
  5. One summary card per day ("table_summary" block, tag "log-daily"):
     counts, top values, slow and failed requests. The cards are what gets
     embedded, in place of one passage per 100 lines.

Times are kept as written (`time`), plus `ts` (the same wall-clock time as a
SQL timestamp) and `utc_offset` (only when the line itself gives one). No time
zone is guessed: old app logs are local time with no offset (CATALOG.md).
Syslog lines have no year; `ts` takes the year from the file name only when
the name has one, and the table gets the tag "year-from-file-name"."""
from __future__ import annotations

import datetime as dt
import re
import statistics
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from harness.parse.model import Block, Parsed, Table

SAMPLE = 200
MIN_SHARE = 0.8
MAX_KV = 30                      # syslog KEY=VALUE columns kept per file
_MONTHS = {m: i for i, m in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}

WEB = re.compile(r'^(\S+) (\S+) (\S+) \[([^\]]+)\] "([^"]*)" (\d{3}|-) (\d+|-)'
                 r'(?: "([^"]*)" "([^"]*)")?(?: (\d+(?:\.\d+)?))?\s*$')
APP = re.compile(r"^(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?)\s+"
                 r"(TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|SEVERE|FATAL|CRITICAL)\s+"
                 r"\[([^\]]*)\]\s+(\S+)\s+-\s?(.*)$")
SYSLOG = re.compile(r"^([A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d) (\S+) ([^:\[\s]+)(?:\[(\d+)\])?: ?(.*)$")
CONT = re.compile(r"^(\s+\S|at |Caused by|\.\.\. \d+ more|Suppressed:)")
KV = re.compile(r"\b([A-Z][A-Z0-9_]{0,15})=(\S*)")
REQ = re.compile(r"\breq(?:uest)?[_-]?id?[=:]\s*(\S+)|\breq=(\S+)", re.I)
HTTP_IN_MSG = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) (\S+) (\d{3}) (\d+)\s*ms\b")
RESERVED = {"in", "out", "from", "to", "user", "order", "group", "select", "where", "end", "table",
            "limit", "offset", "on", "as", "and", "or", "not", "all", "any", "case", "when", "then", "else"}
YEAR = re.compile(r"(?<!\d)(19[89]\d|20\d\d)(?!\d)")


# ---- times -------------------------------------------------------------------

def _offset(s: str | None) -> str | None:
    if not s:
        return None
    if s == "Z":
        return "+00:00"
    s = s.replace(":", "")
    return f"{s[:3]}:{s[3:5]}"


def web_time(s: str):
    """'18/Mar/2025:14:02:12 -0400' -> ('2025-03-18 14:02:12', '-04:00')."""
    m = re.match(r"(\d\d)/([A-Z][a-z]{2})/(\d{4}):(\d\d:\d\d:\d\d)(?: ([+-]\d{4}))?", s)
    if not m or m.group(2) not in _MONTHS:
        return None, None
    return f"{m.group(3)}-{_MONTHS[m.group(2)]:02d}-{m.group(1)} {m.group(4)}", _offset(m.group(5))


def iso_time(s: str):
    """'2017-11-04 22:00:26,995' -> ('2017-11-04 22:00:26.995', None);
    '2018-03-13T00:00:02.146Z' -> ('2018-03-13 00:00:02.146', '+00:00')."""
    m = re.match(r"(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)(?:[.,](\d+))?(Z|[+-]\d\d:?\d\d)?$", s)
    if not m:
        return None, None
    frac = f".{m.group(3)}" if m.group(3) else ""
    return f"{m.group(1)} {m.group(2)}{frac}", _offset(m.group(4))


def syslog_time(s: str, year: int | None):
    m = re.match(r"([A-Z][a-z]{2}) ([ \d]\d) (\d\d:\d\d:\d\d)", s)
    if not m or not year or m.group(1) not in _MONTHS:
        return None
    return f"{year}-{_MONTHS[m.group(1)]:02d}-{int(m.group(2)):02d} {m.group(3)}"


def _num(v: str | None):
    return None if v in (None, "", "-") else v


# ---- one parser per family -----------------------------------------------------

class Family:
    name = ""
    pattern: re.Pattern
    columns: list[str] = []
    types: dict[str, str] = {}

    def __init__(self, path: str, header: dict):
        self.path, self.header = path, header

    def row(self, m: re.Match) -> dict:
        raise NotImplementedError

    def day(self, row: dict) -> str:
        return (row.get("ts") or "")[:10] or "unknown day"


class WebAccess(Family):
    name = "web_access"
    pattern = WEB
    columns = ["client_ip", "ident", "auth_user", "time", "ts", "utc_offset", "request", "method", "path",
               "protocol", "status", "bytes", "referer", "user_agent", "duration_s"]
    types = {"ts": "timestamp", "status": "integer", "bytes": "bigint", "duration_s": "numeric"}

    def row(self, m):
        ts, off = web_time(m.group(4))
        req = m.group(5)
        parts = req.split(" ")
        method, path, proto = (parts + [None, None, None])[:3] if len(parts) <= 3 else (parts[0], " ".join(parts[1:-1]), parts[-1])
        return {"client_ip": m.group(1), "ident": _num(m.group(2)), "auth_user": _num(m.group(3)),
                "time": m.group(4), "ts": ts, "utc_offset": off, "request": req, "method": method,
                "path": path, "protocol": proto, "status": _num(m.group(6)), "bytes": _num(m.group(7)),
                "referer": _num(m.group(8)), "user_agent": _num(m.group(9)), "duration_s": _num(m.group(10))}


class AppLog(Family):
    name = "app_log"
    pattern = APP
    columns = ["host", "time", "ts", "utc_offset", "level", "thread", "logger", "req_id", "message",
               "http_method", "http_path", "http_status", "duration_ms"]
    types = {"ts": "timestamp", "http_status": "integer", "duration_ms": "integer"}

    def row(self, m):
        ts, off = iso_time(m.group(1))
        msg = m.group(5)
        r = REQ.search(msg)
        h = HTTP_IN_MSG.search(msg)
        return {"host": self.header.get("host"), "time": m.group(1), "ts": ts, "utc_offset": off,
                "level": m.group(2), "thread": m.group(3), "logger": m.group(4),
                "req_id": (r.group(1) or r.group(2)) if r else None, "message": msg,
                "http_method": h.group(1) if h else None, "http_path": h.group(2) if h else None,
                "http_status": h.group(3) if h else None, "duration_ms": h.group(4) if h else None}


class Syslog(Family):
    """RFC 3164. The message's KEY=VALUE pairs (a firewall's SRC=, DPT=, ...)
    become their own columns, found by reading the file, not named here."""
    name = "syslog"
    pattern = SYSLOG
    base = ["time", "ts", "host", "process", "pid", "tag", "message"]

    def __init__(self, path, header):
        super().__init__(path, header)
        name = PurePosixPath(path.split("::")[-1]).name
        y = YEAR.search(name)
        self.year = int(y.group(1)) if y else None
        self.keys: list[str] = []

    def row(self, m):
        msg = m.group(5)
        tag = None
        t = re.match(r"\[([^\]]{1,60})\]\s*", msg)
        if t:
            tag, msg = t.group(1), msg[t.end():]
        row = {"time": m.group(1), "ts": syslog_time(m.group(1), self.year), "host": m.group(2),
               "process": m.group(3), "pid": m.group(4), "tag": tag, "message": msg}
        for k, v in KV.findall(msg):
            k = k.lower()
            if k in RESERVED:
                k = f"kv_{k}"       # IN= would be a column named "in", a SQL word
            if k in self.base:
                continue
            if k not in self.keys:
                if len(self.keys) >= MAX_KV:
                    continue
                self.keys.append(k)
            row[k] = v or None
        return row

    @property
    def columns(self):
        return self.base + self.keys

    @property
    def types(self):
        return {"ts": "timestamp", "pid": "integer"}


FAMILIES = [WebAccess, AppLog, Syslog]


def detect(lines: list[str]) -> type[Family] | None:
    sample = [ln for ln in lines[:SAMPLE] if ln.strip() and not CONT.match(ln)]
    if not sample:
        return None
    best, share = None, 0.0
    for fam in FAMILIES:
        s = sum(bool(fam.pattern.match(ln)) for ln in sample) / len(sample)
        if s > share:
            best, share = fam, s
    return best if share >= MIN_SHARE else None


# ---- the read ------------------------------------------------------------------

def _header(lines: list[str]) -> tuple[list[str], dict]:
    head = []
    for ln in lines:
        if not ln.startswith("#"):
            break
        head.append(ln)
    kv = {}
    for ln in head:
        for k, v in re.findall(r"\b(host|hostname|server)=(\S+)", ln):
            kv["host"] = v
    return head, kv


def read_log(text: str, path: str) -> Parsed | None:
    """Rows for a log of a known family; None when no family fits."""
    lines = text.splitlines()
    head, kv = _header(lines)
    body_start = len(head)
    fam_cls = detect(lines[body_start:])
    if fam_cls is None:
        return None
    fam = fam_cls(path, kv)
    out = Parsed()
    if head:
        out.blocks.append(Block("log_header", "\n".join(head), f"lines 1-{len(head)}"))
    rows: list[dict] = []
    first_line: list[int] = []
    last_line: list[int] = []
    unmatched: list[tuple[int, str]] = []
    for i in range(body_start, len(lines)):
        ln = lines[i]
        if not ln.strip():
            continue
        m = fam.pattern.match(ln)
        if m:
            rows.append(fam.row(m))
            first_line.append(i + 1)
            last_line.append(i + 1)
        elif rows and CONT.match(ln) and last_line[-1] == i:   # right after its row (or its trace)
            rows[-1]["message"] = (rows[-1].get("message") or "") + "\n" + ln
            last_line[-1] = i + 1
        else:
            unmatched.append((i + 1, ln))
    cols = fam.columns
    t = Table("rows", cols, family=fam.name, types=dict(fam.types))
    if fam.name == "syslog" and fam.year:
        t.tags.append("year-from-file-name")
    for r, a, b in zip(rows, first_line, last_line):
        t.add([r.get(c) for c in cols], a if a == b else f"{a}-{b}")
    out.tables.append(t)
    # unmatched lines: text blocks of up to 100 lines, so nothing is lost
    for j in range(0, len(unmatched), 100):
        part = unmatched[j:j + 100]
        out.blocks.append(Block("log", "\n".join(x for _, x in part),
                                f"lines {part[0][0]}-{part[-1][0]}", tags=["unmatched"]))
    if unmatched:
        out.notes.append(f"{len(unmatched)} line(s) matched no {fam.name} pattern; kept as text")
    out.blocks += daily_cards(fam.name, path, rows, first_line, last_line)
    return out


# ---- daily summary cards ---------------------------------------------------------

def _top(c: Counter, n: int = 3) -> str:
    return ", ".join(f"{k} ({v:,})" for k, v in c.most_common(n) if k is not None)


def _p(vals: list[float], q: float):
    if not vals:
        return None
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(q * len(vals)))]


def _shape(msg: str) -> str:
    """'SMTP slow 811ms' -> 'SMTP slow #ms': messages that differ only in
    numbers count as one kind."""
    msg = REQ.sub("", msg.split("\n")[0])
    return re.sub(r"\d+", "#", msg).strip()[:90]


def daily_cards(family: str, path: str, rows: list[dict], first: list[int], last: list[int]) -> list[Block]:
    by_day: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        day = (r.get("ts") or "")[:10] or (r.get("time") or "")[:6] or "unknown day"
        by_day[day].append(i)
    name = path.removeprefix("data/raw/")
    out = []
    for day, idx in by_day.items():
        rs = [rows[i] for i in idx]
        a, b = min(first[i] for i in idx), max(last[i] for i in idx)
        hours = Counter((r.get("ts") or r.get("time") or "")[11:13] for r in rs)
        label = {"web_access": "web access log", "app_log": "application log", "syslog": "syslog"}[family]
        lines = [f"Daily summary of {label} {name}, {day} (lines {a}-{b}): "
                 f"{len(rs):,} lines."]
        if family == "web_access":
            st = Counter(r["status"] for r in rs)
            cls = Counter((s or "?")[0] + "xx" for s in (r["status"] for r in rs))
            bad = [r for r in rs if (r["status"] or "").startswith(("4", "5"))]
            fivexx = [r for r in rs if (r["status"] or "").startswith("5")]
            durs = [float(r["duration_s"]) for r in rs if r.get("duration_s")]
            lines.append("Status: " + ", ".join(f"{k} {v:,}" for k, v in sorted(cls.items())) + "; "
                         f"top codes {_top(st, 4)}.")
            lines.append(f"Top paths: {_top(Counter(r['path'] for r in rs))}.")
            if fivexx:
                h = Counter(r["ts"][11:13] for r in fivexx if r.get("ts")).most_common(1)
                lines.append(f"Server errors (5xx): {len(fivexx):,}; most at hour {h[0][0]}:00 "
                             f"({h[0][1]:,}); paths {_top(Counter(r['path'] for r in fivexx))}; "
                             f"first at {fivexx[0]['time']}.")
            if bad:
                lines.append(f"Client and server errors by path: {_top(Counter(r['path'] for r in bad))}.")
            if durs:
                lines.append(f"Duration seconds: median {statistics.median(durs):.3f}, "
                             f"p95 {_p(durs, 0.95):.3f}, max {max(durs):.3f}.")
            lines.append(f"Top clients: {_top(Counter(r['user_agent'] for r in rs))}.")
        elif family == "app_log":
            lv = Counter(r["level"] for r in rs)
            lines.append("Levels: " + ", ".join(f"{k} {v:,}" for k, v in lv.most_common()) + ".")
            lines.append(f"Loggers: {_top(Counter(r['logger'] for r in rs), 5)}.")
            warn = [r for r in rs if r["level"] in ("WARN", "WARNING", "ERROR", "SEVERE", "FATAL", "CRITICAL")]
            if warn:
                kinds = Counter(f"{r['level']} {r['logger']}: {_shape(r['message'])}" for r in warn)
                lines.append("Warnings and errors: " + "; ".join(f"{k} x{v:,}" for k, v in kinds.most_common(5)) + ".")
                lines.append(f"First warning or error at {warn[0]['time']}, last at {warn[-1]['time']}.")
            durs = [int(r["duration_ms"]) for r in rs if r.get("duration_ms")]
            if durs:
                lines.append(f"Request ms: median {statistics.median(durs):.0f}, p95 {_p(durs, 0.95)}, "
                             f"max {max(durs)}; HTTP status {_top(Counter(r['http_status'] for r in rs if r['http_status']))}.")
        else:
            lines.append(f"Processes: {_top(Counter(r['process'] for r in rs))}; tags: "
                         f"{_top(Counter(r['tag'] for r in rs), 5)}.")
            for k in ("src", "dst", "proto", "dpt"):
                vals = Counter(r.get(k) for r in rs if r.get(k))
                if vals:
                    lines.append(f"Top {k.upper()}: {_top(vals, 4)}.")
        if hours and len(rs) > 1:
            h, n = max(hours.items(), key=lambda kv: kv[1])
            if h:
                lines.append(f"Busiest hour: {h}:00 ({n:,} lines).")
        out.append(Block("table_summary", "\n".join(lines), f"lines {a}-{b} ({day})",
                         fields={"date": day, "family": family, "rows": len(rs)},
                         tags=["log-daily"]))
    return out
