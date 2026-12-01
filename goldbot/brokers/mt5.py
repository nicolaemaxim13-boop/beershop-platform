"""Bybit TradFi via MetaTrader 5.

Bybit TradFi (gold, silver, FX, indices CFDs) runs on MT5. The official ``MetaTrader5`` Python package talks to a
running MT5 terminal, therefore this connector works on Windows (or Wine) with the terminal installed and logged in
to your Bybit TradFi account. Server name and symbol suffix are shown in the MT5 terminal / Bybit TradFi page.
"""
from __future__ import annotations

from ..config import Settings
from ..models import Candle, InstrumentSpec, OrderResult, Position, Side
from .base import Broker, BrokerError

_TF = {"1m": "TIMEFRAME_M1", "5m": "TIMEFRAME_M5", "15m": "TIMEFRAME_M15", "30m": "TIMEFRAME_M30",
       "1h": "TIMEFRAME_H1", "4h": "TIMEFRAME_H4", "1d": "TIMEFRAME_D1"}


class MT5Broker(Broker):
    name = "mt5"

    def __init__(self, settings: Settings, mt5_module=None):
        if mt5_module is None:
            try:
                import MetaTrader5 as mt5_module  # type: ignore
            except ImportError as e:  # pragma: no cover - depends on platform
                raise BrokerError("pip install MetaTrader5 (Windows only) and run the MT5 terminal") from e
        self.mt5 = mt5_module
        self.s = settings

    def connect(self) -> None:
        kw = {}
        if self.s.mt5_path:
            kw["path"] = self.s.mt5_path
        if self.s.mt5_login:
            kw.update(login=self.s.mt5_login, password=self.s.mt5_password, server=self.s.mt5_server)
        if not self.mt5.initialize(**kw):
            raise BrokerError(f"MT5 initialize failed: {self.mt5.last_error()}")
        for sym in self.s.symbol_map.values():
            if not self.mt5.symbol_select(sym, True):
                raise BrokerError(f"symbol {sym!r} not found in MT5 Market Watch — check GOLDBOT_SYMBOL_MAP")

    def close(self) -> None:
        self.mt5.shutdown()

    def get_candles(self, symbol, timeframe, limit):
        rates = self.mt5.copy_rates_from_pos(symbol, getattr(self.mt5, _TF[timeframe]), 0, limit)
        if rates is None:
            raise BrokerError(f"copy_rates failed: {self.mt5.last_error()}")
        return [Candle(int(r["time"]), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]),
                       float(r["tick_volume"])) for r in rates]

    def get_quote(self, symbol):
        t = self.mt5.symbol_info_tick(symbol)
        if t is None:
            raise BrokerError(f"no tick for {symbol}")
        return float(t.bid), float(t.ask)

    def get_spec(self, symbol):
        i = self.mt5.symbol_info(symbol)
        if i is None:
            raise BrokerError(f"no symbol_info for {symbol}")
        return InstrumentSpec(symbol, float(i.trade_contract_size), float(i.volume_min), float(i.volume_step),
                              float(i.volume_max), float(i.point))

    def get_equity(self):
        a = self.mt5.account_info()
        if a is None:
            raise BrokerError(f"account_info failed: {self.mt5.last_error()}")
        return float(a.equity)

    def get_positions(self, symbol=None):
        raw = self.mt5.positions_get(symbol=symbol) if symbol else self.mt5.positions_get()
        out = []
        for p in raw or []:
            if p.magic != self.s.mt5_magic:
                continue  # never touch positions opened manually or by other EAs
            spec = self.get_spec(p.symbol)
            out.append(Position(str(p.ticket), p.symbol, Side.BUY if p.type == self.mt5.POSITION_TYPE_BUY else Side.SELL,
                                float(p.volume), float(p.price_open), float(p.sl) or None, float(p.tp) or None,
                                int(p.time), spec.contract_size))
        return out

    def _send(self, req: dict) -> OrderResult:
        res = self.mt5.order_send(req)
        if res is None:
            return OrderResult(False, message=f"order_send returned None: {self.mt5.last_error()}")
        ok = res.retcode == self.mt5.TRADE_RETCODE_DONE
        return OrderResult(ok, str(res.order), float(res.price), float(res.volume),
                           f"retcode={res.retcode} {res.comment}", res._asdict() if hasattr(res, "_asdict") else {})

    def _round_price(self, symbol: str, price: float | None) -> float:
        if price is None:
            return 0.0
        digits = self.mt5.symbol_info(symbol).digits
        return round(price, digits)

    def market_order(self, symbol, side, qty, stop_loss, take_profit, comment=""):
        bid, ask = self.get_quote(symbol)
        req = {
            "action": self.mt5.TRADE_ACTION_DEAL, "symbol": symbol, "volume": float(qty),
            "type": self.mt5.ORDER_TYPE_BUY if side is Side.BUY else self.mt5.ORDER_TYPE_SELL,
            "price": ask if side is Side.BUY else bid,
            "sl": self._round_price(symbol, stop_loss), "tp": self._round_price(symbol, take_profit),
            "deviation": 30, "magic": self.s.mt5_magic, "comment": (comment or "goldbot")[:31],
            "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self._filling(symbol),
        }
        return self._send(req)

    def close_position(self, position, comment=""):
        bid, ask = self.get_quote(position.symbol)
        buy = position.side is Side.BUY
        req = {
            "action": self.mt5.TRADE_ACTION_DEAL, "symbol": position.symbol, "volume": position.qty,
            "type": self.mt5.ORDER_TYPE_SELL if buy else self.mt5.ORDER_TYPE_BUY,
            "position": int(position.id), "price": bid if buy else ask, "deviation": 30,
            "magic": self.s.mt5_magic, "comment": (comment or "goldbot close")[:31],
            "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self._filling(position.symbol),
        }
        return self._send(req)

    def _filling(self, symbol: str) -> int:
        """Pick a filling mode the symbol supports (bit flags in symbol_info.filling_mode: 1=FOK, 2=IOC)."""
        mode = getattr(self.mt5.symbol_info(symbol), "filling_mode", 0)
        if mode & 2:
            return self.mt5.ORDER_FILLING_IOC
        if mode & 1:
            return self.mt5.ORDER_FILLING_FOK
        return self.mt5.ORDER_FILLING_RETURN
