"""Trading strategies. A strategy looks only at *closed* candles and returns a Signal or None."""
from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Sequence

from .indicators import atr, donchian, ema, rsi
from .models import Candle, Position, Side, Signal


@dataclass
class TrendPullbackParams:
    ema_fast: int = 50
    ema_slow: int = 200
    rsi_period: int = 14
    rsi_long_trigger: float = 40.0  # RSI dips below then crosses back above -> long
    rsi_short_trigger: float = 60.0
    atr_period: int = 14
    sl_atr: float = 1.5
    rr: float = 2.0  # take-profit in R multiples
    exit_on_trend_flip: bool = True


@dataclass
class BreakoutParams:
    channel: int = 40
    ema_filter: int = 200
    atr_period: int = 14
    sl_atr: float = 2.0
    rr: float = 2.5
    min_atr_pct: float = 0.0005  # skip dead markets (ATR / price)


class Strategy:
    name = "base"
    params: object

    def warmup(self) -> int:
        raise NotImplementedError

    def on_bar(self, candles: Sequence[Candle], position: Position | None) -> Signal | None:
        raise NotImplementedError

    def params_dict(self) -> dict:
        return {f.name: getattr(self.params, f.name) for f in fields(self.params)}


class TrendPullback(Strategy):
    """Trade pullbacks in the direction of the EMA trend; stops sized by ATR."""

    name = "trend_pullback"

    def __init__(self, params: TrendPullbackParams | None = None):
        self.params = params or TrendPullbackParams()

    def warmup(self) -> int:
        p = self.params
        return max(p.ema_slow, p.rsi_period, p.atr_period) + 2

    def on_bar(self, candles, position):
        p = self.params
        if len(candles) < self.warmup():
            return None
        closes = [c.close for c in candles]
        ef, es = ema(closes, p.ema_fast), ema(closes, p.ema_slow)
        r = rsi(closes, p.rsi_period)
        a = atr([c.high for c in candles], [c.low for c in candles], closes, p.atr_period)
        if None in (ef[-1], es[-1], r[-1], r[-2], a[-1]):
            return None
        uptrend = ef[-1] > es[-1] and closes[-1] > es[-1]
        downtrend = ef[-1] < es[-1] and closes[-1] < es[-1]

        if position is not None:
            if p.exit_on_trend_flip and (
                (position.side is Side.BUY and ef[-1] < es[-1]) or (position.side is Side.SELL and ef[-1] > es[-1])
            ):
                return Signal("close", reason="trend flip")
            return None

        price, dist = closes[-1], a[-1] * p.sl_atr
        if uptrend and r[-2] < p.rsi_long_trigger <= r[-1]:
            return Signal("open", Side.BUY, price - dist, price + dist * p.rr, f"pullback long RSI {r[-1]:.1f}")
        if downtrend and r[-2] > p.rsi_short_trigger >= r[-1]:
            return Signal("open", Side.SELL, price + dist, price - dist * p.rr, f"pullback short RSI {r[-1]:.1f}")
        return None


class Breakout(Strategy):
    """Donchian channel breakout filtered by long EMA."""

    name = "breakout"

    def __init__(self, params: BreakoutParams | None = None):
        self.params = params or BreakoutParams()

    def warmup(self) -> int:
        p = self.params
        return max(p.channel, p.ema_filter, p.atr_period) + 2

    def on_bar(self, candles, position):
        p = self.params
        if len(candles) < self.warmup() or position is not None:
            return None
        closes = [c.close for c in candles]
        highs, lows = [c.high for c in candles], [c.low for c in candles]
        up, lo = donchian(highs, lows, p.channel)
        e = ema(closes, p.ema_filter)
        a = atr(highs, lows, closes, p.atr_period)
        if None in (up[-1], lo[-1], e[-1], a[-1]):
            return None
        price = closes[-1]
        if a[-1] / price < p.min_atr_pct:
            return None
        dist = a[-1] * p.sl_atr
        if price > up[-1] and price > e[-1]:
            return Signal("open", Side.BUY, price - dist, price + dist * p.rr, "channel breakout up")
        if price < lo[-1] and price < e[-1]:
            return Signal("open", Side.SELL, price + dist, price - dist * p.rr, "channel breakout down")
        return None


STRATEGIES = {
    TrendPullback.name: (TrendPullback, TrendPullbackParams),
    Breakout.name: (Breakout, BreakoutParams),
}


def build_strategy(name: str, params: dict | None = None) -> Strategy:
    try:
        cls, pcls = STRATEGIES[name]
    except KeyError:
        raise ValueError(f"unknown strategy {name!r}; available: {sorted(STRATEGIES)}") from None
    allowed = {f.name for f in fields(pcls)}
    unknown = set(params or {}) - allowed
    if unknown:
        raise ValueError(f"unknown params for {name}: {sorted(unknown)}")
    return cls(pcls(**(params or {})))
