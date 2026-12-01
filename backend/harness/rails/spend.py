"""Spend meter rail (ADR-0005, HR-009). Checks the run budget and the monthly
cap before every model call, using the pinned price table. A model with no
price row cannot run, so nothing is ever billed at an unknown rate."""
from __future__ import annotations

import csv
import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path

import yaml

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
    spent_run: float = 0.0
    used: dict = field(default_factory=dict)   # model_id -> price row actually used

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

    def check(self, model_id: str, est_input_tokens: int, max_output_tokens: int) -> None:
        p = self.price(model_id)
        worst = cost_of(p, Usage(est_input_tokens, max_output_tokens))
        if worst == 0:
            return
        if self.spent_run + worst > self.run_cap_usd:
            raise BudgetExceeded(
                f"next call could cost ${worst:.4f}; run spend ${self.spent_run:.4f} "
                f"would pass this run's budget of ${self.run_cap_usd:.2f}")
        if self.month_spent() + self.spent_run + worst > self.monthly_cap_usd:
            raise BudgetExceeded(f"next call would pass the ${self.monthly_cap_usd:.2f} monthly cap")

    def record(self, model_id: str, usage: Usage, what: str = "") -> float:
        c = cost_of(self.price(model_id), usage)
        self.spent_run += c
        if c > 0 and self.ledger:
            new = not self.ledger.exists()
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger.open("a", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["date", "model_id", "usd", "what"])
                w.writerow([dt.datetime.now().isoformat(timespec="seconds"),
                            model_id, f"{c:.6f}", what])
        return c
