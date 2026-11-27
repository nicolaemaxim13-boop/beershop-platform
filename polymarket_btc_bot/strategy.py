"""Стратегія: «ймовірність, що ціна втримається над/під ціною відкриття».

Модель — броунівський рух без дрейфу:
    P(Up) = Φ( ln(S / S0) / (σ_s * sqrt(T)) )
де S — поточна ціна, S0 — ціна відкриття вікна, σ_s — волатильність за
секунду, T — секунд до кінця вікна.

Купуємо ту сторону, де модельна ймовірність перевищує ціну акції
(best ask) + комісію щонайменше на MIN_EDGE.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def prob_up(spot: float, open_price: float, vol_per_sec: float, seconds_left: float) -> float:
    if seconds_left <= 0 or vol_per_sec <= 0:
        return 1.0 if spot > open_price else (0.0 if spot < open_price else 0.5)
    z = math.log(spot / open_price) / (vol_per_sec * math.sqrt(seconds_left))
    return norm_cdf(z)


def taker_fee_per_share(price: float, rate: float) -> float:
    return rate * min(price, 1.0 - price)


@dataclass
class Signal:
    side: str  # "UP" або "DOWN"
    price: float  # ціна покупки (best ask)
    model_p: float  # модельна ймовірність виграшу цієї сторони
    edge: float  # model_p - price - fee


def decide(
    *,
    spot: float,
    open_price: float,
    vol_per_sec: float,
    seconds_left: float,
    up_ask: Optional[float],
    down_ask: Optional[float],
    min_edge: float,
    min_price: float,
    max_price: float,
    entry_min_sec: float,
    entry_max_sec: float,
    vol_multiplier: float = 1.0,
    fee_rate: float = 0.0,
) -> Optional[Signal]:
    if not (entry_min_sec <= seconds_left <= entry_max_sec):
        return None
    p_up = prob_up(spot, open_price, vol_per_sec * vol_multiplier, seconds_left)
    best: Optional[Signal] = None
    for side, p, ask in (("UP", p_up, up_ask), ("DOWN", 1.0 - p_up, down_ask)):
        if ask is None or not (min_price <= ask <= max_price):
            continue
        edge = p - ask - taker_fee_per_share(ask, fee_rate)
        if edge >= min_edge and (best is None or edge > best.edge):
            best = Signal(side, ask, p, edge)
    return best
