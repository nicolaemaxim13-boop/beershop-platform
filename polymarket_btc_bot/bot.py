"""Бот для 5-хвилинних ринків «Bitcoin Up or Down» на Polymarket.

Запуск:  python -m polymarket_btc_bot.bot
"""
from __future__ import annotations

import csv
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Optional

import requests

from .config import Config
from .market import Market, find_market, get_book, window_start
from .prices import PriceFeed
from .strategy import decide, taker_fee_per_share
from .trader import make_trader, shares_for_stake

log = logging.getLogger("bot")


@dataclass
class Trade:
    ts: float
    slug: str
    side: str
    price: float
    shares: float
    model_p: float
    edge: float
    open_price: float
    spot: float
    seconds_left: float
    end_ts: int
    fee: float
    order_id: str
    mode: str
    result: str = "pending"
    pnl: float = 0.0


@dataclass
class State:
    market: Optional[Market] = None
    trades_in_window: dict[int, int] = field(default_factory=dict)
    pending: list[Trade] = field(default_factory=list)
    day: str = ""
    daily_pnl: float = 0.0
    next_lookup: float = 0.0
    vol: float = 0.0
    vol_ts: float = 0.0


def settle_pnl(t: Trade, open_price: float, close_price: float) -> tuple[str, float]:
    """Up виграє, якщо ціна закриття >= ціни відкриття (правило Polymarket)."""
    up_won = close_price >= open_price
    won = (t.side == "UP") == up_won
    payout = t.shares if won else 0.0
    return ("WIN" if won else "LOSS"), payout - t.shares * t.price - t.fee


class Bot:
    def __init__(self, cfg: Config):
        cfg.validate()
        self.cfg = cfg
        self.http = requests.Session()
        self.feed = PriceFeed(self.http)
        self.trader = make_trader(cfg)
        self.st = State()

    # ---------- журнал ----------
    def _write(self, t: Trade) -> None:
        new = not os.path.exists(self.cfg.trades_csv)
        with open(self.cfg.trades_csv, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(asdict(t).keys()))
            if new:
                w.writeheader()
            w.writerow(asdict(t))

    # ---------- ризик ----------
    def _roll_day(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self.st.day:
            self.st.day, self.st.daily_pnl = today, 0.0

    def _can_trade(self, start: int) -> bool:
        if os.path.exists(self.cfg.kill_switch_file):
            return False
        if self.st.daily_pnl <= -abs(self.cfg.daily_loss_limit_usd):
            return False
        return self.st.trades_in_window.get(start, 0) < self.cfg.max_trades_per_window

    # ---------- розрахунок закритих вікон ----------
    def _settle(self, now: float) -> None:
        still = []
        for t in self.st.pending:
            if now < t.end_ts + 70:  # чекаємо, поки закриється хвилинна свічка
                still.append(t)
                continue
            try:
                close = self.feed.close_price(t.end_ts)
            except Exception as e:
                log.warning("Не вдалося отримати ціну закриття: %s", e)
                close = None
            if close is None:
                still.append(t)
                continue
            t.result, t.pnl = settle_pnl(t, t.open_price, close)
            self.st.daily_pnl += t.pnl
            self._write(t)
            log.info("%s %s %s: PnL %+.2f$ | за день %+.2f$", t.result, t.slug, t.side, t.pnl, self.st.daily_pnl)
        self.st.pending = still

    # ---------- один крок ----------
    def step(self) -> None:
        now = time.time()
        self._roll_day()
        self._settle(now)

        start = window_start(now)
        secs_left = start + 300 - now

        if self.st.market is None or self.st.market.start_ts != start:
            self.st.market = None
            if now < self.st.next_lookup:
                return
            self.st.next_lookup = now + 5
            mk = find_market(self.cfg.gamma_url, start, self.http)
            if not mk:
                log.debug("Ринок для вікна %s ще не знайдено", start)
                return
            self.st.market = mk
            log.info("Ринок: %s (%s)", mk.slug, mk.question)

        if not (self.cfg.entry_min_sec <= secs_left <= self.cfg.entry_max_sec):
            return
        if not self._can_trade(start):
            return

        mk = self.st.market
        open_px = self.feed.open_price(start)
        if open_px is None:
            return
        if now - self.st.vol_ts > 60:
            self.st.vol, self.st.vol_ts = self.feed.vol_per_second(), now
        spot = self.feed.spot()
        up_book = get_book(self.cfg.clob_url, mk.up_token, self.http)
        down_book = get_book(self.cfg.clob_url, mk.down_token, self.http)

        sig = decide(
            spot=spot,
            open_price=open_px,
            vol_per_sec=self.st.vol,
            seconds_left=secs_left,
            up_ask=up_book.best_ask,
            down_ask=down_book.best_ask,
            min_edge=self.cfg.min_edge,
            min_price=self.cfg.min_price,
            max_price=self.cfg.max_price,
            entry_min_sec=self.cfg.entry_min_sec,
            entry_max_sec=self.cfg.entry_max_sec,
            vol_multiplier=self.cfg.vol_multiplier,
            fee_rate=self.cfg.taker_fee_rate,
        )
        log.debug(
            "T-%3.0fs spot=%.2f open=%.2f upAsk=%s downAsk=%s -> %s",
            secs_left, spot, open_px, up_book.best_ask, down_book.best_ask, sig,
        )
        if not sig:
            return

        book = up_book if sig.side == "UP" else down_book
        shares = shares_for_stake(self.cfg.stake_usd, sig.price, self.cfg.min_shares)
        shares = min(shares, float(int(book.ask_size)))  # не більше, ніж є на найкращій ціні
        if shares < self.cfg.min_shares:
            return

        token = mk.up_token if sig.side == "UP" else mk.down_token
        fill = self.trader.buy(token, sig.price, shares)
        if not fill.ok:
            log.warning("Ордер не виконано: %s", fill.error)
            return

        self.st.trades_in_window[start] = self.st.trades_in_window.get(start, 0) + 1
        t = Trade(
            ts=now, slug=mk.slug, side=sig.side, price=sig.price, shares=fill.shares,
            model_p=round(sig.model_p, 4), edge=round(sig.edge, 4), open_price=open_px,
            spot=spot, seconds_left=round(secs_left, 1), end_ts=mk.end_ts,
            fee=round(fill.shares * taker_fee_per_share(sig.price, self.cfg.taker_fee_rate), 4),
            order_id=fill.order_id, mode="paper" if self.cfg.dry_run else "live",
        )
        self.st.pending.append(t)
        log.info(
            "КУПЛЕНО %s %.0f акцій @ %.3f | модель %.1f%% | edge %.1f%% | T-%.0fs | BTC %.2f vs open %.2f",
            sig.side, fill.shares, sig.price, sig.model_p * 100, sig.edge * 100, secs_left, spot, open_px,
        )

    def run(self) -> None:
        log.info("Старт. Режим: %s", "ПАПЕРОВИЙ (DRY_RUN)" if self.cfg.dry_run else "РЕАЛЬНІ ГРОШІ")
        while True:
            try:
                self.step()
            except KeyboardInterrupt:
                raise
            except Exception as e:
                log.exception("Помилка кроку: %s", e)
                time.sleep(3)
            time.sleep(self.cfg.poll_seconds)


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        Bot(Config.from_env()).run()
    except KeyboardInterrupt:
        log.info("Зупинено")


if __name__ == "__main__":
    main()
