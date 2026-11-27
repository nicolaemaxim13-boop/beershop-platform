import json
import math

from polymarket_btc_bot.bot import Trade, settle_pnl
from polymarket_btc_bot.market import market_slug, parse_book, parse_event, window_start
from polymarket_btc_bot.prices import vol_from_closes
from polymarket_btc_bot.strategy import decide, prob_up
from polymarket_btc_bot.trader import shares_for_stake

VOL = 0.0008 / math.sqrt(60)  # ~0.08% за хвилину

BASE = dict(min_edge=0.05, min_price=0.1, max_price=0.92, entry_min_sec=15,
            entry_max_sec=150, vol_multiplier=1.0, fee_rate=0.0)


def test_window_and_slug():
    assert window_start(1_700_000_123) == 1_700_000_100
    assert market_slug(1_700_000_100) == "btc-updown-5m-1700000100"


def test_prob_up_symmetry_and_direction():
    assert abs(prob_up(100, 100, VOL, 60) - 0.5) < 1e-9
    assert prob_up(100.2, 100, VOL, 60) > 0.9
    assert prob_up(99.8, 100, VOL, 60) < 0.1
    # менше часу -> впевненіше
    assert prob_up(100.05, 100, VOL, 10) > prob_up(100.05, 100, VOL, 200)


def test_decide_buys_underpriced_up():
    sig = decide(spot=100.15, open_price=100, vol_per_sec=VOL, seconds_left=60,
                 up_ask=0.70, down_ask=0.32, **BASE)
    assert sig and sig.side == "UP" and sig.edge > 0.05


def test_decide_skips_fair_price_and_outside_window():
    p = prob_up(100.05, 100, VOL, 60)
    assert decide(spot=100.05, open_price=100, vol_per_sec=VOL, seconds_left=60,
                  up_ask=round(p, 2), down_ask=round(1 - p, 2), **BASE) is None
    assert decide(spot=100.3, open_price=100, vol_per_sec=VOL, seconds_left=250,
                  up_ask=0.5, down_ask=0.5, **BASE) is None


def test_decide_respects_max_price_and_fees():
    assert decide(spot=101, open_price=100, vol_per_sec=VOL, seconds_left=30,
                  up_ask=0.97, down_ask=0.03, **BASE) is None
    kw = {**BASE, "fee_rate": 1.0}  # величезна комісія з'їдає перевагу
    assert decide(spot=100.1, open_price=100, vol_per_sec=VOL, seconds_left=60,
                  up_ask=0.75, down_ask=0.27, **kw) is None


def test_parse_event_and_book():
    ev = {"slug": "btc-updown-5m-1", "markets": [{
        "outcomes": json.dumps(["Up", "Down"]),
        "clobTokenIds": json.dumps(["111", "222"]),
        "conditionId": "0xabc", "question": "BTC up or down?", "acceptingOrders": True}]}
    m = parse_event(ev, 1)
    assert m.up_token == "111" and m.down_token == "222" and m.end_ts == 301
    ev["markets"][0]["outcomes"] = json.dumps(["Down", "Up"])
    assert parse_event(ev, 1).up_token == "222"
    b = parse_book({"bids": [{"price": "0.4", "size": "10"}],
                    "asks": [{"price": "0.6", "size": "5"}, {"price": "0.55", "size": "7"}]})
    assert b.best_bid == 0.4 and b.best_ask == 0.55 and b.ask_size == 7


def test_sizing_and_settlement():
    assert shares_for_stake(5, 0.6, 5) == 8
    assert shares_for_stake(2, 0.6, 5) == 0
    t = Trade(0, "s", "UP", 0.6, 10, 0.7, 0.1, 100, 100.1, 60, 300, 0.1, "x", "paper")
    assert settle_pnl(t, 100, 100.5) == ("WIN", 10 - 6 - 0.1)
    assert settle_pnl(t, 100, 100) [0] == "WIN"  # рівно = Up
    assert settle_pnl(t, 100, 99.9) == ("LOSS", -6.1)


def test_vol_from_closes():
    assert vol_from_closes([100.0] * 61) == 0.0
    assert vol_from_closes([100.0, 101.0]) > 0  # запасне значення


def test_full_step_paper(monkeypatch, tmp_path):
    from polymarket_btc_bot import bot as botmod
    from polymarket_btc_bot.config import Config
    from polymarket_btc_bot.market import BookTop, Market

    start = 1_700_000_100
    now = [start + 240.0]  # T-60s
    monkeypatch.setattr(botmod.time, "time", lambda: now[0])
    monkeypatch.setattr(botmod, "find_market", lambda *a: Market("btc-updown-5m-x", start, start + 300, "U", "D"))
    books = {"U": BookTop(0.68, 0.70, 100), "D": BookTop(0.30, 0.32, 100)}
    monkeypatch.setattr(botmod, "get_book", lambda url, tok, s=None: books[tok])

    cfg = Config(trades_csv=str(tmp_path / "t.csv"), kill_switch_file=str(tmp_path / "STOP"))
    b = botmod.Bot(cfg)
    monkeypatch.setattr(b.feed, "open_price", lambda s: 100_000.0)
    monkeypatch.setattr(b.feed, "spot", lambda: 100_150.0)
    monkeypatch.setattr(b.feed, "vol_per_second", lambda: VOL)
    monkeypatch.setattr(b.feed, "close_price", lambda e: 100_200.0)

    b.step()
    assert len(b.st.pending) == 1 and b.st.pending[0].side == "UP"
    b.step()  # ліміт 1 угода на вікно
    assert len(b.st.pending) == 1
    now[0] = start + 300 + 80
    b.step()
    assert not b.st.pending and b.st.daily_pnl > 0
    assert "WIN" in (tmp_path / "t.csv").read_text()
