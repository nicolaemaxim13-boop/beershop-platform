"""Пошук 5-хвилинних ринків «Bitcoin Up or Down» на Polymarket та читання стакану."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

import requests

WINDOW = 300  # 5 хвилин


def window_start(ts: float) -> int:
    """Початок 5-хв вікна (unix, кратний 300), в яке потрапляє ts."""
    return int(ts) // WINDOW * WINDOW


def market_slug(start_ts: int) -> str:
    # Polymarket називає ці ринки btc-updown-5m-<unix час початку вікна>
    return f"btc-updown-5m-{start_ts}"


@dataclass
class Market:
    slug: str
    start_ts: int
    end_ts: int
    up_token: str
    down_token: str
    condition_id: str = ""
    question: str = ""


def _as_list(v):
    return json.loads(v) if isinstance(v, str) else list(v or [])


def parse_event(event: dict, start_ts: int) -> Optional[Market]:
    """Витягує токени Up/Down з відповіді Gamma API /events."""
    for m in event.get("markets") or []:
        outcomes = [o.strip().lower() for o in _as_list(m.get("outcomes"))]
        tokens = _as_list(m.get("clobTokenIds"))
        if len(outcomes) != 2 or len(tokens) != 2 or "up" not in outcomes:
            continue
        if m.get("closed") or m.get("acceptingOrders") is False:
            continue
        up_i = outcomes.index("up")
        return Market(
            slug=event.get("slug", ""),
            start_ts=start_ts,
            end_ts=start_ts + WINDOW,
            up_token=str(tokens[up_i]),
            down_token=str(tokens[1 - up_i]),
            condition_id=m.get("conditionId", ""),
            question=m.get("question", ""),
        )
    return None


def find_market(gamma_url: str, start_ts: int, session: requests.Session | None = None) -> Optional[Market]:
    s = session or requests
    slug = market_slug(start_ts)
    r = s.get(f"{gamma_url}/events", params={"slug": slug}, timeout=10)
    r.raise_for_status()
    data = r.json()
    events = data if isinstance(data, list) else [data]
    for ev in events:
        mk = parse_event(ev, start_ts)
        if mk:
            return mk
    return None


@dataclass
class BookTop:
    best_bid: Optional[float]
    best_ask: Optional[float]
    ask_size: float


def parse_book(book: dict) -> BookTop:
    bids = [(float(b["price"]), float(b["size"])) for b in book.get("bids") or []]
    asks = [(float(a["price"]), float(a["size"])) for a in book.get("asks") or []]
    best_bid = max((p for p, _ in bids), default=None)
    best_ask = min((p for p, _ in asks), default=None)
    ask_size = sum(sz for p, sz in asks if p == best_ask) if best_ask is not None else 0.0
    return BookTop(best_bid, best_ask, ask_size)


def get_book(clob_url: str, token_id: str, session: requests.Session | None = None) -> BookTop:
    s = session or requests
    r = s.get(f"{clob_url}/book", params={"token_id": token_id}, timeout=5)
    r.raise_for_status()
    return parse_book(r.json())
