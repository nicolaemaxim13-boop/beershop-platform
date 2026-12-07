"""Position sizing and account-level guards."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .models import InstrumentSpec


@dataclass
class RiskConfig:
    risk_per_trade_pct: float = 0.5  # % of equity lost if stop is hit
    max_daily_loss_pct: float = 2.0  # stop opening trades for the UTC day after this drawdown
    max_open_positions: int = 2  # across all symbols
    max_leverage: float = 10.0  # notional / equity cap per trade
    max_spread_pct: float = 0.05  # skip entries if spread is wider (% of price)
    # UTC hours when new entries are allowed; gold/silver CFDs have a daily break around 21-22 UTC
    trading_hours_utc: tuple[int, int] = (1, 20)
    trade_weekends: bool = False


def round_qty(qty: float, spec: InstrumentSpec) -> float:
    if qty <= 0:
        return 0.0
    steps = math.floor(qty / spec.qty_step + 1e-9)
    q = round(steps * spec.qty_step, 10)
    q = min(q, spec.max_qty)
    return q if q >= spec.min_qty else 0.0


def position_size(equity: float, entry: float, stop: float, spec: InstrumentSpec, cfg: RiskConfig) -> float:
    """Quantity (broker units) such that hitting the stop loses ``risk_per_trade_pct`` of equity."""
    dist = abs(entry - stop)
    if equity <= 0 or dist <= 0 or entry <= 0:
        return 0.0
    risk_cash = equity * cfg.risk_per_trade_pct / 100.0
    qty = risk_cash / (dist * spec.contract_size)
    max_by_lev = equity * cfg.max_leverage / (entry * spec.contract_size)
    return round_qty(min(qty, max_by_lev), spec)


@dataclass
class DailyGuard:
    """Tracks equity at the start of each UTC day and blocks entries after max daily loss."""

    cfg: RiskConfig
    day: str = ""
    start_equity: float = 0.0
    halted: bool = False
    notes: list[str] = field(default_factory=list)

    def update(self, equity: float, now: datetime | None = None) -> None:
        now = now or datetime.now(timezone.utc)
        d = now.strftime("%Y-%m-%d")
        if d != self.day:
            self.day, self.start_equity, self.halted = d, equity, False
        if self.start_equity > 0:
            dd = (self.start_equity - equity) / self.start_equity * 100
            if dd >= self.cfg.max_daily_loss_pct and not self.halted:
                self.halted = True
                self.notes.append(f"{d}: daily loss {dd:.2f}% >= {self.cfg.max_daily_loss_pct}%, entries halted")


def entry_allowed(cfg: RiskConfig, now: datetime, bid: float, ask: float) -> tuple[bool, str]:
    if not cfg.trade_weekends and now.weekday() >= 5:
        return False, "weekend"
    start, end = cfg.trading_hours_utc
    if not (start <= now.hour < end):
        return False, f"outside trading hours {start}-{end} UTC"
    mid = (bid + ask) / 2
    if mid > 0 and (ask - bid) / mid * 100 > cfg.max_spread_pct:
        return False, f"spread too wide ({ask - bid:.3f})"
    return True, ""
