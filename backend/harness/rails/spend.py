"""Spend meter rail (ADR-0005, HR-009, ADR-0025). Checks the run budget and
the monthly cap before every paid call, using the pinned price table. A model
with no price row cannot run, so nothing is ever billed at an unknown rate.

Three kinds of paid call use this meter (ADR-0025):
- "llm": the answer model. The run budget (--budget) and the monthly cap apply.
- "embed": the embedder (voyage-4). The monthly cap applies. The embedder's
  own token cap is its run limit.
- "vision": the image reader (Haiku). The monthly cap applies. The image
  reader's own dollar cap (--cap) is its run limit.
All three kinds write one ledger line per paid call. The kind is the first
word of the line's "what" field, for example "embed/document"."""
from __future__ import annotations

import csv
import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from harness.paths import results_dir
from harness.types import Usage

PRICES_FILE = Path(__file__).resolve().parent.parent / "prices.yaml"


class BudgetExceeded(RuntimeError):
    pass


class UnknownPrice(RuntimeError):
    pass


def load_prices(path: Path = PRICES_FILE) -> dict:
    return yaml.safe_load(path.read_text())["models"]


def cost_of(price: dict, u: Usage) -> float:
    per = 1_000_000
    return (u.input_tokens * price["input"] + u.output_tokens * price["output"]
            + u.cache_read_tokens * price.get("cache_read", price["input"])
            + u.cache_write_tokens * price.get("cache_write", price["input"])) / per


@dataclass
class SpendMeter:
    prices: dict
    run_cap_usd: float = 0.0
    monthly_cap_usd: float = 10.0
    ledger: Path | None = None          # results/spend-ledger.csv
    spent_run: float = 0.0              # "llm" spend in this run (the --budget gate)
    used: dict = field(default_factory=dict)   # model_id -> price row actually used
    spent_by_kind: dict = field(default_factory=dict)   # kind -> USD in this run
    spent_unlogged: float = 0.0         # spend recorded while no ledger was set

    def price(self, model_id: str) -> dict:
        if model_id not in self.prices:
            raise UnknownPrice(
                f"no price for {model_id!r} in harness/prices.yaml; add it with "
                "its source and date before running this model")
        self.used[model_id] = self.prices[model_id]
        return self.prices[model_id]

    def is_free(self, model_id: str) -> bool:
        p = self.price(model_id)
        return p["input"] == 0 and p["output"] == 0

    def month_spent(self) -> float:
        if not self.ledger or not self.ledger.exists():
            return 0.0
        month = dt.date.today().strftime("%Y-%m")
        with self.ledger.open() as f:
            return sum(float(r["usd"]) for r in csv.DictReader(f)
                       if r["date"].startswith(month))

    def check(self, model_id: str, est_input_tokens: int, max_output_tokens: int,
              *, kind: str = "llm") -> None:
        """Raise BudgetExceeded if the worst case of the next call would pass a
        cap. Call it before the call, never after: a budget stop is never retried."""
        p = self.price(model_id)
        worst = cost_of(p, Usage(est_input_tokens, max_output_tokens))
        if worst == 0:
            return
        if kind == "llm" and self.spent_run + worst > self.run_cap_usd:
            raise BudgetExceeded(
                f"next call could cost ${worst:.4f}; run spend ${self.spent_run:.4f} "
                f"would pass this run's budget of ${self.run_cap_usd:.2f}")
        # Lines this run already wrote are in month_spent(). Only spend that was
        # never written to a ledger is added on top, so nothing counts twice.
        if self.month_spent() + self.spent_unlogged + worst > self.monthly_cap_usd:
            raise BudgetExceeded(
                f"next {kind} call could cost ${worst:.4f}; it would pass the "
                f"${self.monthly_cap_usd:.2f} monthly cap")

    def record(self, model_id: str, usage: Usage, what: str = "", *, kind: str = "llm") -> float:
        c = cost_of(self.price(model_id), usage)
        if kind == "llm":
            self.spent_run += c
        self.spent_by_kind[kind] = self.spent_by_kind.get(kind, 0.0) + c
        if c > 0 and self.ledger:
            new = not self.ledger.exists()
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger.open("a", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["date", "model_id", "usd", "what"])
                w.writerow([dt.datetime.now().isoformat(timespec="seconds"),
                            model_id, f"{c:.6f}", what or kind])
        elif c > 0:
            self.spent_unlogged += c
        return c


def ledger_path() -> Path:
    return results_dir() / "spend-ledger.csv"


def ledger_meter(monthly_cap_usd: float = 10.0, run_cap_usd: float = 0.0) -> SpendMeter:
    """A meter that reads and writes the real monthly ledger. Paid parts that
    were given no meter use this one, so no paid call ever skips the cap."""
    return SpendMeter(load_prices(), run_cap_usd=run_cap_usd,
                      monthly_cap_usd=monthly_cap_usd, ledger=ledger_path())


def attach_spend(parts, meter: SpendMeter) -> None:
    """Give one meter to every part that makes paid calls of its own
    (the embedder, the parser's image reader). A part says so with a
    `spend` attribute."""
    for part in parts:
        if part is not None and hasattr(part, "spend"):
            part.spend = meter
