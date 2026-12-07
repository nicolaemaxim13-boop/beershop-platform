"""Historical data helpers: CSV import/export and a synthetic price generator for demos/tests."""
from __future__ import annotations

import csv
import math
import random
from datetime import datetime, timezone
from pathlib import Path

from .models import Candle

# rough reference levels used only by the synthetic generator
BASE_PRICE = {"XAU": 2650.0, "XAG": 31.0}
ANNUAL_VOL = {"XAU": 0.16, "XAG": 0.28}


def metal_of(symbol: str) -> str:
    s = symbol.upper()
    for key in BASE_PRICE:
        if s.startswith(key):
            return key
    return "XAU"


def generate_candles(symbol: str, n: int, tf_seconds: int = 900, seed: int = 7, start_ts: int | None = None,
                     drift: float = 0.0) -> list[Candle]:
    """Geometric Brownian motion with regime switching (trend / range) — realistic enough to exercise strategies."""
    m = metal_of(symbol)
    rng = random.Random(f"{symbol}:{seed}")
    price = BASE_PRICE[m]
    bars_per_year = 365 * 86400 / tf_seconds
    sigma = ANNUAL_VOL[m] / math.sqrt(bars_per_year)
    ts = start_ts if start_ts is not None else 1_700_000_000 - (1_700_000_000 % tf_seconds)
    regime_drift, out = drift, []
    for i in range(n):
        if i % 300 == 0:
            regime_drift = drift + rng.choice([-1, 0, 0, 1]) * sigma * 0.08
        o = price
        sub = [o]
        for _ in range(6):
            sub.append(sub[-1] * math.exp(regime_drift / 6 + sigma / math.sqrt(6) * rng.gauss(0, 1)))
        c = sub[-1]
        h = max(sub) * (1 + abs(rng.gauss(0, sigma * 0.15)))
        lo = min(sub) * (1 - abs(rng.gauss(0, sigma * 0.15)))
        out.append(Candle(ts, round(o, 3), round(h, 3), round(lo, 3), round(c, 3), round(rng.uniform(50, 500), 2)))
        price, ts = c, ts + tf_seconds
    return out


def load_csv(path: str | Path) -> list[Candle]:
    """Load OHLCV CSV. Accepts headers time/ts/date + open/high/low/close[/volume|tick_volume].

    Time may be unix seconds, unix ms, or ISO-8601 (MT5 export "2024.01.02 00:15" is also supported).
    """
    out: list[Candle] = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        sample = f.read(2048)
        f.seek(0)
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        reader = csv.DictReader(f, dialect=dialect)
        for row in reader:
            r = {k.strip().lower().strip("<>"): v for k, v in row.items() if k}
            t = r.get("time") or r.get("ts") or r.get("timestamp") or r.get("date") or r.get("datetime")
            if t is None:
                raise ValueError("CSV needs a time/ts/date column")
            if r.get("date") and r.get("time") and ":" in r["time"]:
                t = f"{r['date']} {r['time']}"
            vol = r.get("volume") or r.get("tick_volume") or r.get("tickvol") or r.get("vol") or 0
            out.append(Candle(_parse_ts(t), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]),
                              float(vol)))
    out.sort(key=lambda c: c.ts)
    return out


def _parse_ts(v: str) -> int:
    v = v.strip()
    if v.replace(".", "", 1).isdigit() and "." not in v[:5]:
        x = float(v)
        return int(x / 1000) if x > 1e11 else int(x)
    v = v.replace(".", "-", 2) if v[4:5] == "." else v
    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def save_csv(candles: list[Candle], path: str | Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["ts", "open", "high", "low", "close", "volume"])
        for c in candles:
            w.writerow([c.ts, c.open, c.high, c.low, c.close, c.volume])
