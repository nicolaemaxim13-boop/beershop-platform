"""Bar-by-bar backtester sharing strategy + risk code with the live engine.

Execution model: the signal is computed on a closed bar, filled at the *next* bar's open +/- half spread
(+ slippage). SL/TP are checked intrabar; if both are inside one bar the stop is assumed to be hit first.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .models import Candle, InstrumentSpec, Position, Side, Trade
from .risk import RiskConfig, position_size
from .strategies import Strategy


@dataclass
class BacktestConfig:
    initial_equity: float = 10_000.0
    spread: float = 0.20  # price units
    slippage: float = 0.0
    commission_per_lot: float = 0.0  # per side
    apply_session_filter: bool = False


@dataclass
class BacktestResult:
    trades: list[Trade]
    equity_curve: list[tuple[int, float]]
    stats: dict = field(default_factory=dict)

    def to_dict(self, max_points: int = 600) -> dict:
        step = max(1, len(self.equity_curve) // max_points)
        return {"stats": self.stats, "trades": [t.to_dict() for t in self.trades],
                "equity_curve": [{"ts": t, "equity": round(e, 2)} for t, e in self.equity_curve[::step]]}


def run_backtest(candles: list[Candle], strategy: Strategy, spec: InstrumentSpec, risk: RiskConfig | None = None,
                 cfg: BacktestConfig | None = None, symbol: str = "XAUUSD") -> BacktestResult:
    risk, cfg = risk or RiskConfig(), cfg or BacktestConfig()
    half = cfg.spread / 2 + cfg.slippage
    balance = cfg.initial_equity
    pos: Position | None = None
    pending = None
    trades: list[Trade] = []
    curve: list[tuple[int, float]] = []
    warm = strategy.warmup()

    def close(price: float, ts: int, reason: str) -> None:
        nonlocal balance, pos
        assert pos is not None
        gross = pos.unrealized(price)
        fee = 2 * cfg.commission_per_lot * pos.qty
        balance += gross - fee
        trades.append(Trade(symbol, pos.side, pos.qty, pos.entry_price, price, pos.opened_ts, ts, gross - fee, reason))
        pos = None

    for i, bar in enumerate(candles):
        # 1) execute order queued on the previous close
        if pending is not None:
            kind, sig = pending
            pending = None
            if kind == "close" and pos is not None:
                close(bar.open - half * pos.side.sign, bar.ts, sig.reason or "signal")
            elif kind == "open" and pos is None:
                fill = bar.open + half * sig.side.sign
                # keep the strategy's stop distance relative to the actual fill
                ref = candles[i - 1].close
                sl = fill + (sig.stop_loss - ref) if sig.stop_loss is not None else None
                tp = fill + (sig.take_profit - ref) if sig.take_profit is not None else None
                qty = position_size(balance, fill, sl, spec, risk) if sl is not None else 0.0
                if qty > 0:
                    pos = Position(f"bt{i}", symbol, sig.side, qty, fill, sl, tp, bar.ts, spec.contract_size)

        # 2) intrabar stop / target
        if pos is not None:
            if pos.side is Side.BUY:
                if pos.stop_loss is not None and bar.low - half <= pos.stop_loss:
                    close(min(pos.stop_loss, bar.open - half), bar.ts, "stop loss")
                elif pos.take_profit is not None and bar.high - half >= pos.take_profit:
                    close(pos.take_profit, bar.ts, "take profit")
            else:
                if pos.stop_loss is not None and bar.high + half >= pos.stop_loss:
                    close(max(pos.stop_loss, bar.open + half), bar.ts, "stop loss")
                elif pos.take_profit is not None and bar.low + half <= pos.take_profit:
                    close(pos.take_profit, bar.ts, "take profit")

        mark = balance + (pos.unrealized(bar.close - half * pos.side.sign) if pos else 0.0)
        curve.append((bar.ts, mark))

        # 3) strategy on the closed bar
        if i + 1 >= warm and i + 1 < len(candles):
            window = candles[max(0, i + 1 - max(warm * 2, 300)) : i + 1]
            sig = strategy.on_bar(window, pos)
            if sig is not None:
                if sig.action == "open" and cfg.apply_session_filter:
                    now = datetime.fromtimestamp(candles[i + 1].ts, timezone.utc)
                    start, end = risk.trading_hours_utc
                    if (not risk.trade_weekends and now.weekday() >= 5) or not (start <= now.hour < end):
                        continue
                pending = (sig.action, sig)

    if pos is not None:
        close(candles[-1].close - half * pos.side.sign, candles[-1].ts, "end of data")
        curve[-1] = (curve[-1][0], balance)
    return BacktestResult(trades, curve, compute_stats(trades, curve, cfg.initial_equity))


def compute_stats(trades: list[Trade], curve: list[tuple[int, float]], initial: float) -> dict:
    final = curve[-1][1] if curve else initial
    wins = [t.pnl for t in trades if t.pnl > 0]
    losses = [t.pnl for t in trades if t.pnl <= 0]
    peak, mdd = initial, 0.0
    for _, e in curve:
        peak = max(peak, e)
        mdd = max(mdd, (peak - e) / peak if peak else 0)
    rets = [(curve[i][1] / curve[i - 1][1] - 1) for i in range(1, len(curve)) if curve[i - 1][1] > 0]
    sharpe = 0.0
    if len(rets) > 2:
        mu = sum(rets) / len(rets)
        sd = math.sqrt(sum((r - mu) ** 2 for r in rets) / (len(rets) - 1))
        if sd > 0 and len(curve) > 1:
            bar_sec = max(1, (curve[-1][0] - curve[0][0]) / (len(curve) - 1))
            sharpe = mu / sd * math.sqrt(365 * 86400 / bar_sec)
    gl = -sum(losses)
    return {
        "initial_equity": round(initial, 2), "final_equity": round(final, 2),
        "return_pct": round((final / initial - 1) * 100, 2) if initial else 0.0,
        "trades": len(trades), "win_rate_pct": round(len(wins) / len(trades) * 100, 1) if trades else 0.0,
        "profit_factor": round(sum(wins) / gl, 2) if gl > 0 else (None if not wins else float("inf")),
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "max_drawdown_pct": round(mdd * 100, 2), "sharpe": round(sharpe, 2),
    }
