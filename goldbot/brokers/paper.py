"""Paper trading: simulated fills on top of any price feed (synthetic or Bybit public market data)."""
from __future__ import annotations

import itertools
import math
import random
import threading
import time

from ..config import timeframe_seconds
from ..data import ANNUAL_VOL, BASE_PRICE, metal_of
from ..models import Candle, InstrumentSpec, OrderResult, Position, Side, Trade
from .base import Broker, BrokerError

# MT5-style CFD contract specs (Bybit TradFi uses the standard 100 oz gold / 5000 oz silver lot)
DEFAULT_SPECS = {
    "XAU": dict(contract_size=100.0, min_qty=0.01, qty_step=0.01, max_qty=50.0, price_step=0.01),
    "XAG": dict(contract_size=5000.0, min_qty=0.01, qty_step=0.01, max_qty=50.0, price_step=0.001),
}
DEFAULT_SPREAD = {"XAU": 0.20, "XAG": 0.025}


class SyntheticFeed:
    """Deterministic wall-clock aligned random walk so the paper bot works fully offline."""

    def __init__(self, seed: int = 11, history: int = 1500):
        self.seed, self.history = seed, history
        self._cache: dict[tuple[str, int], list[Candle]] = {}
        self._lock = threading.Lock()

    def _bar(self, symbol: str, ts: int, open_: float, tf: int, frac: float = 1.0) -> Candle:
        m = metal_of(symbol)
        rng = random.Random(f"{symbol}:{self.seed}:{ts}")
        sigma = ANNUAL_VOL[m] / math.sqrt(365 * 86400 / tf)
        steps = 12
        path = [open_]
        for _ in range(steps):
            path.append(path[-1] * math.exp(sigma / math.sqrt(steps) * rng.gauss(0, 1)))
        upto = max(1, int(steps * frac))
        sub = path[: upto + 1]
        return Candle(ts, round(open_, 3), round(max(sub), 3), round(min(sub), 3), round(sub[-1], 3),
                      round(rng.uniform(50, 500) * frac, 2))

    def get_candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        tf = timeframe_seconds(timeframe)
        now = time.time()
        cur = int(now // tf * tf)
        with self._lock:
            bars = self._cache.get((symbol, tf))
            if not bars:
                start = cur - self.history * tf
                price, bars = BASE_PRICE[metal_of(symbol)], []
                for ts in range(start, cur, tf):
                    b = self._bar(symbol, ts, price, tf)
                    bars.append(b)
                    price = b.close
            while bars[-1].ts + tf < cur:
                bars.append(self._bar(symbol, bars[-1].ts + tf, bars[-1].close, tf))
            bars = bars[-max(self.history, limit + 1):]
            self._cache[(symbol, tf)] = bars
            forming = self._bar(symbol, cur, bars[-1].close, tf, (now - cur) / tf)
        return (bars + [forming])[-limit:]

    def get_quote(self, symbol: str) -> tuple[float, float]:
        last = self.get_candles(symbol, "1m", 1)[-1].close
        half = DEFAULT_SPREAD[metal_of(symbol)] / 2
        return last - half, last + half


class PaperBroker(Broker):
    name = "paper"
    is_live = False

    def __init__(self, feed, equity: float = 10_000.0, commission_per_lot: float = 0.0, timeframe_hint: str = "1m"):
        self.feed = feed
        self.balance = equity
        self.commission_per_lot = commission_per_lot
        self.positions: dict[str, Position] = {}
        self.trades: list[Trade] = []
        self._checked: dict[str, int] = {}
        self._ids = itertools.count(1)
        self._tf = timeframe_hint
        self._lock = threading.RLock()

    # --- market data ---------------------------------------------------------------------------
    def get_candles(self, symbol, timeframe, limit):
        return self.feed.get_candles(symbol, timeframe, limit)

    def get_quote(self, symbol):
        return self.feed.get_quote(symbol)

    def get_spec(self, symbol):
        if hasattr(self.feed, "get_spec") and getattr(self.feed, "name", "") == "bybit":
            return self.feed.get_spec(symbol)
        return InstrumentSpec(symbol=symbol, **DEFAULT_SPECS[metal_of(symbol)])

    # --- account -------------------------------------------------------------------------------
    def get_equity(self):
        with self._lock:
            self._check_stops()
            eq = self.balance
            for p in self.positions.values():
                bid, ask = self.get_quote(p.symbol)
                eq += p.unrealized(bid if p.side is Side.BUY else ask)
            return eq

    def get_positions(self, symbol=None):
        with self._lock:
            self._check_stops()
            return [p for p in self.positions.values() if symbol is None or p.symbol == symbol]

    def market_order(self, symbol, side, qty, stop_loss, take_profit, comment=""):
        if qty <= 0:
            raise BrokerError("qty must be positive")
        bid, ask = self.get_quote(symbol)
        price = ask if side is Side.BUY else bid
        spec = self.get_spec(symbol)
        with self._lock:
            pid = f"P{next(self._ids)}"
            self.positions[pid] = Position(pid, symbol, side, qty, price, stop_loss, take_profit, int(time.time()),
                                           spec.contract_size)
            self._checked[pid] = int(time.time())
            self.balance -= self.commission_per_lot * qty
        return OrderResult(True, pid, price, qty, "filled (paper)")

    def close_position(self, position, comment=""):
        bid, ask = self.get_quote(position.symbol)
        price = bid if position.side is Side.BUY else ask
        with self._lock:
            t = self._close(position.id, price, comment or "manual")
        return OrderResult(t is not None, position.id, price, position.qty, "closed (paper)")

    # --- internals -----------------------------------------------------------------------------
    def _close(self, pid: str, price: float, reason: str) -> Trade | None:
        p = self.positions.pop(pid, None)
        if p is None:
            return None
        self._checked.pop(pid, None)
        gross = p.unrealized(price)
        self.balance += gross - self.commission_per_lot * p.qty  # entry commission was charged on open
        pnl = gross - 2 * self.commission_per_lot * p.qty
        t = Trade(p.symbol, p.side, p.qty, p.entry_price, price, p.opened_ts, int(time.time()), pnl, reason)
        self.trades.append(t)
        return t

    def _check_stops(self) -> None:
        """Close positions whose SL/TP was touched by a 1m bar since the last check (SL wins ties).

        The forming bar is re-checked on every call; the minute in which the position was opened is skipped
        because its high/low may predate the fill."""
        for pid, p in list(self.positions.items()):
            since = self._checked.get(pid, p.opened_ts)
            bars = [b for b in self.feed.get_candles(p.symbol, self._tf, 240) if b.ts >= since]
            for b in bars:
                hit = _hit(p, b)
                if hit:
                    self._close(pid, hit[0], hit[1])
                    break
            if bars and pid in self.positions:
                self._checked[pid] = bars[-1].ts


def _hit(p: Position, b: Candle) -> tuple[float, str] | None:
    if p.side is Side.BUY:
        if p.stop_loss is not None and b.low <= p.stop_loss:
            return min(p.stop_loss, b.open), "stop loss"
        if p.take_profit is not None and b.high >= p.take_profit:
            return max(p.take_profit, b.open), "take profit"
    else:
        if p.stop_loss is not None and b.high >= p.stop_loss:
            return max(p.stop_loss, b.open), "stop loss"
        if p.take_profit is not None and b.low <= p.take_profit:
            return min(p.take_profit, b.open), "take profit"
    return None
