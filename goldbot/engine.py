"""Live trading loop: polls the broker, runs the strategy on every newly closed bar, enforces risk rules."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from typing import Callable

from .brokers.base import Broker
from .config import Settings, timeframe_seconds
from .models import Side
from .risk import DailyGuard, RiskConfig, entry_allowed, position_size
from .storage import Journal
from .strategies import build_strategy

log = logging.getLogger("goldbot")


@dataclass
class EngineConfig:
    symbols: dict[str, bool] = field(default_factory=lambda: {"XAUUSD": True, "XAGUSD": True})
    strategy: str = "trend_pullback"
    strategy_params: dict = field(default_factory=dict)
    risk: RiskConfig = field(default_factory=RiskConfig)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["risk"]["trading_hours_utc"] = list(self.risk.trading_hours_utc)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "EngineConfig":
        risk_d = dict(d.get("risk") or {})
        if "trading_hours_utc" in risk_d:
            risk_d["trading_hours_utc"] = tuple(risk_d["trading_hours_utc"])
        allowed = {f.name for f in fields(RiskConfig)}
        cfg = cls(symbols=dict(d.get("symbols") or cls().symbols), strategy=d.get("strategy", "trend_pullback"),
                  strategy_params=dict(d.get("strategy_params") or {}),
                  risk=RiskConfig(**{k: v for k, v in risk_d.items() if k in allowed}))
        build_strategy(cfg.strategy, cfg.strategy_params)  # validate
        return cfg


class BotEngine:
    def __init__(self, settings: Settings, broker: Broker, journal: Journal,
                 clock: Callable[[], float] = time.time):
        self.s, self.broker, self.journal, self.clock = settings, broker, journal, clock
        saved = journal.get("engine_config")
        self.config = EngineConfig.from_dict(saved) if saved else EngineConfig()
        self.strategy = build_strategy(self.config.strategy, self.config.strategy_params)
        self.guard = DailyGuard(self.config.risk)
        self.tf = timeframe_seconds(settings.timeframe)
        self.last_bar: dict[str, int] = {}
        self.running = False
        self.last_error = ""
        self.last_equity = 0.0
        self._last_equity_log = 0.0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.RLock()

    # --- control -------------------------------------------------------------------------------
    def update_config(self, cfg: EngineConfig) -> None:
        with self._lock:
            self.config = cfg
            self.strategy = build_strategy(cfg.strategy, cfg.strategy_params)
            self.guard.cfg = cfg.risk
            self.last_bar.clear()
            self.journal.set("engine_config", cfg.to_dict())
            self.journal.event(f"config updated: strategy={cfg.strategy}", data=cfg.to_dict())

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self.running = True
        self._thread = threading.Thread(target=self._loop, name="goldbot-engine", daemon=True)
        self._thread.start()
        self.journal.event(f"bot started ({self.broker.name}, {self.s.timeframe})")

    def stop(self) -> None:
        self._stop.set()
        self.running = False
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)
        self.journal.event("bot stopped")

    def flatten(self) -> int:
        """Emergency: stop the bot and close every bot-owned position."""
        self.stop()
        n = 0
        for p in self.broker.get_positions():
            if p.symbol not in self.s.symbol_map.values():
                continue
            res = self.broker.close_position(p, "flatten")
            self.journal.order(p.symbol, p.side.opposite().value, p.qty, res.price, None, None, res.ok, res.order_id,
                               res.message, "flatten")
            n += res.ok
        self.journal.event(f"flatten: closed {n} position(s)", level="warning")
        return n

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.step()
                self.last_error = ""
            except Exception as e:  # keep the loop alive; surface the error in the UI
                self.last_error = f"{type(e).__name__}: {e}"
                log.exception("engine step failed")
                self.journal.event(f"error: {self.last_error}", level="error")
            self._stop.wait(self.s.poll_seconds)

    # --- core ----------------------------------------------------------------------------------
    def step(self) -> None:
        with self._lock:
            now = self.clock()
            equity = self.broker.get_equity()
            self.last_equity = equity
            self.guard.update(equity, datetime.fromtimestamp(now, timezone.utc))
            if now - self._last_equity_log >= 60:
                self.journal.equity(equity)
                self._last_equity_log = now
            for logical, enabled in self.config.symbols.items():
                if enabled and logical in self.s.symbol_map:
                    self._process(logical, self.s.symbol_map[logical], equity, now)

    def _process(self, logical: str, sym: str, equity: float, now: float) -> None:
        candles = self.broker.get_candles(sym, self.s.timeframe, max(self.strategy.warmup() * 2, 300))
        closed = [c for c in candles if c.ts + self.tf <= now]
        if not closed or self.last_bar.get(logical) == closed[-1].ts:
            return
        self.last_bar[logical] = closed[-1].ts
        positions = self.broker.get_positions(sym)
        pos = positions[0] if positions else None
        sig = self.strategy.on_bar(closed, pos)
        if sig is None:
            return

        if sig.action == "close" and pos is not None:
            res = self.broker.close_position(pos, sig.reason)
            self.journal.order(sym, pos.side.opposite().value, pos.qty, res.price, None, None, res.ok, res.order_id,
                               res.message, sig.reason)
            self.journal.event(f"close {logical}: {sig.reason} -> {res.message}", symbol=logical)
            return
        if sig.action != "open" or pos is not None or sig.side is None:
            return

        risk = self.config.risk
        if self.guard.halted:
            self.journal.event(f"skip {logical} entry: daily loss limit", level="warning", symbol=logical)
            return
        if len(self.broker.get_positions()) >= risk.max_open_positions:
            self.journal.event(f"skip {logical} entry: max open positions", symbol=logical)
            return
        bid, ask = self.broker.get_quote(sym)
        ok, why = entry_allowed(risk, datetime.fromtimestamp(now, timezone.utc), bid, ask)
        if not ok:
            self.journal.event(f"skip {logical} entry: {why}", symbol=logical)
            return
        price = ask if sig.side is Side.BUY else bid
        shift = price - closed[-1].close  # keep SL/TP distances relative to the real fill price
        sl = sig.stop_loss + shift if sig.stop_loss is not None else None
        tp = sig.take_profit + shift if sig.take_profit is not None else None
        if sl is None:
            self.journal.event(f"skip {logical}: strategy gave no stop loss", level="warning", symbol=logical)
            return
        spec = self.broker.get_spec(sym)
        qty = position_size(equity, price, sl, spec, risk)
        if qty <= 0:
            self.journal.event(f"skip {logical}: size below minimum lot ({spec.min_qty})", level="warning",
                               symbol=logical)
            return
        res = self.broker.market_order(sym, sig.side, qty, sl, tp, f"gb {self.strategy.name}")
        self.journal.order(sym, sig.side.value, qty, res.price, sl, tp, res.ok, res.order_id, res.message, sig.reason)
        self.journal.event(f"open {sig.side.value} {qty} {logical} @ {res.price:.3f} SL {sl:.3f} TP "
                           f"{(tp or 0):.3f}: {sig.reason} -> {res.message}",
                           level="info" if res.ok else "error", symbol=logical)

    # --- status --------------------------------------------------------------------------------
    def status(self) -> dict:
        positions = []
        try:
            for p in self.broker.get_positions():
                bid, ask = self.broker.get_quote(p.symbol)
                d = p.to_dict()
                d["mark"] = bid if p.side is Side.BUY else ask
                d["unrealized"] = round(p.unrealized(d["mark"]), 2)
                positions.append(d)
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"
        return {
            "running": self.running, "broker": self.broker.name, "live": self.broker.is_live,
            "timeframe": self.s.timeframe, "equity": round(self.last_equity, 2),
            "daily_halted": self.guard.halted, "day_start_equity": round(self.guard.start_equity, 2),
            "last_error": self.last_error, "positions": positions, "symbol_map": self.s.symbol_map,
            "config": self.config.to_dict(), "strategy_params": self.strategy.params_dict(),
        }
