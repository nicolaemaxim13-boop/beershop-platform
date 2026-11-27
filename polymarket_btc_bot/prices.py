"""Ціна BTC та волатильність (Binance, з запасним Coinbase).

Увага: Polymarket розраховує ринок за Chainlink BTC/USD, а не за Binance.
Різниця зазвичай кілька доларів, але біля ціни відкриття це має значення —
саме тому стратегія вимагає запас (MIN_EDGE) і не торгує «на межі».
"""
from __future__ import annotations

import math
import statistics
from typing import Optional

import requests

BINANCE = "https://api.binance.com/api/v3"
COINBASE = "https://api.exchange.coinbase.com/products/BTC-USD"


class PriceFeed:
    def __init__(self, session: requests.Session | None = None):
        self.s = session or requests.Session()
        self._open_cache: dict[int, float] = {}

    # --- поточна ціна ---
    def spot(self) -> float:
        try:
            r = self.s.get(f"{BINANCE}/ticker/price", params={"symbol": "BTCUSDT"}, timeout=3)
            r.raise_for_status()
            return float(r.json()["price"])
        except Exception:
            r = self.s.get(f"{COINBASE}/ticker", timeout=3)
            r.raise_for_status()
            return float(r.json()["price"])

    # --- 1-хв свічки: [(open_ts, open, close)] ---
    def minute_candles(self, limit: int = 61, end_ts: Optional[int] = None) -> list[tuple[int, float, float]]:
        try:
            params = {"symbol": "BTCUSDT", "interval": "1m", "limit": limit}
            if end_ts:
                params["endTime"] = end_ts * 1000
            r = self.s.get(f"{BINANCE}/klines", params=params, timeout=5)
            r.raise_for_status()
            return [(int(k[0]) // 1000, float(k[1]), float(k[4])) for k in r.json()]
        except Exception:
            r = self.s.get(f"{COINBASE}/candles", params={"granularity": 60}, timeout=5)
            r.raise_for_status()
            rows = sorted(r.json())[-limit:]  # [time, low, high, open, close, volume]
            return [(int(c[0]), float(c[3]), float(c[4])) for c in rows]

    def open_price(self, start_ts: int) -> Optional[float]:
        """Ціна на початку вікна = open 1-хв свічки, що починається в start_ts."""
        if start_ts in self._open_cache:
            return self._open_cache[start_ts]
        for ts, o, _ in self.minute_candles(limit=10, end_ts=start_ts + 60):
            if ts == start_ts:
                self._open_cache[start_ts] = o
                return o
        return None

    def close_price(self, end_ts: int) -> Optional[float]:
        """Ціна в кінці вікна = close свічки, що закінчується в end_ts."""
        for ts, _, c in self.minute_candles(limit=10, end_ts=end_ts):
            if ts == end_ts - 60:
                return c
        return None

    def vol_per_second(self) -> float:
        """σ лог-доходності за 1 секунду (оцінка з останніх 60 хвилинних свічок)."""
        candles = self.minute_candles(limit=61)
        return vol_from_closes([c for _, _, c in candles])


def vol_from_closes(closes: list[float]) -> float:
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    if len(rets) < 10:
        return 0.0006 / math.sqrt(60)  # ~0.06%/хв як запасний варіант
    return statistics.pstdev(rets) / math.sqrt(60)
