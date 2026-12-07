import math
from datetime import datetime, timezone

import pytest

from goldbot.backtest import BacktestConfig, run_backtest
from goldbot.data import generate_candles, load_csv
from goldbot.indicators import atr, donchian, ema, rsi
from goldbot.models import Candle, InstrumentSpec, Position, Side, Signal
from goldbot.risk import DailyGuard, RiskConfig, entry_allowed, position_size, round_qty
from goldbot.strategies import Strategy, build_strategy

GOLD = InstrumentSpec("XAUUSD", contract_size=100, min_qty=0.01, qty_step=0.01, max_qty=50)


def test_indicators_basic():
    assert ema([5.0] * 30, 10)[-1] == pytest.approx(5.0)
    assert ema([1, 2, 3], 5) == [None, None, None]
    assert rsi(list(range(1, 40)), 14)[-1] == 100.0
    assert rsi([10 - i * 0.1 for i in range(40)], 14)[-1] == pytest.approx(0.0)
    a = atr([11] * 20, [9] * 20, [10] * 20, 14)
    assert a[13] is None and a[-1] == pytest.approx(2.0)
    up, lo = donchian([1, 2, 3, 4, 5], [0, 1, 2, 3, 4], 3)
    assert up[3] == 3 and lo[3] == 0 and up[2] is None


def test_position_size_risk_and_leverage():
    cfg = RiskConfig(risk_per_trade_pct=1.0, max_leverage=100)
    # risk $100, stop $10 away, 100 oz/lot -> 0.1 lot
    assert position_size(10_000, 2600, 2590, GOLD, cfg) == pytest.approx(0.10)
    # leverage cap: 1x of 10k equity at 2600*100 per lot = 0.038 -> 0.03
    assert position_size(10_000, 2600, 2599.9, GOLD, RiskConfig(risk_per_trade_pct=1, max_leverage=1)) == 0.03
    assert position_size(100, 2600, 2590, GOLD, cfg) == 0.0  # below min lot
    assert round_qty(0.0299999, GOLD) == 0.02 and round_qty(0.03, GOLD) == 0.03


def test_entry_filters_and_daily_guard():
    cfg = RiskConfig(trading_hours_utc=(1, 20), max_spread_pct=0.05)
    monday_noon = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    assert entry_allowed(cfg, monday_noon, 2600, 2600.3)[0]
    assert not entry_allowed(cfg, monday_noon, 2600, 2603)[0]  # spread
    assert entry_allowed(cfg, datetime(2026, 11, 28, 12, tzinfo=timezone.utc), 1, 1)[1] == "weekend"
    assert not entry_allowed(cfg, datetime(2026, 11, 30, 21, tzinfo=timezone.utc), 1, 1)[0]

    g = DailyGuard(RiskConfig(max_daily_loss_pct=2))
    g.update(10_000, monday_noon)
    g.update(9_850, monday_noon)
    assert not g.halted
    g.update(9_790, monday_noon)
    assert g.halted
    g.update(9_790, datetime(2026, 12, 1, 0, 5, tzinfo=timezone.utc))  # new day resets
    assert not g.halted and g.start_equity == 9_790


def test_build_strategy_validation():
    assert build_strategy("breakout", {"channel": 20}).params.channel == 20
    with pytest.raises(ValueError):
        build_strategy("nope")
    with pytest.raises(ValueError):
        build_strategy("trend_pullback", {"bogus": 1})


class OneShot(Strategy):
    """Opens a long on the first eligible bar with fixed SL/TP distances."""

    name = "oneshot"

    def __init__(self, sl=5.0, tp=10.0):
        self.sl, self.tp, self.params = sl, tp, None

    def warmup(self):
        return 2

    def on_bar(self, candles, position):
        if position is None and len(candles) == 2:
            c = candles[-1].close
            return Signal("open", Side.BUY, c - self.sl, c + self.tp, "test")
        return None


def bars(rows):
    return [Candle(i * 900, *r) for i, r in enumerate(rows)]


def test_backtest_take_profit_and_next_bar_fill():
    data = bars([(100, 101, 99, 100), (100, 101, 99, 100), (100, 100.5, 99.5, 100), (100, 111, 99, 110), (110, 111, 109, 110)])
    res = run_backtest(data, OneShot(), GOLD, RiskConfig(risk_per_trade_pct=1, max_leverage=1000),
                       BacktestConfig(10_000, spread=0.0))
    t = res.trades[0]
    assert t.entry_price == 100 and t.exit_price == 110 and t.reason == "take profit"
    assert t.qty == pytest.approx(0.2)  # $100 risk / ($5 * 100oz)
    assert res.stats["final_equity"] == pytest.approx(10_000 + 10 * 0.2 * 100)


def test_backtest_stop_wins_when_both_hit():
    data = bars([(100, 101, 99, 100), (100, 101, 99, 100), (100, 100.5, 99.5, 100), (100, 120, 80, 100)])
    res = run_backtest(data, OneShot(), GOLD, RiskConfig(risk_per_trade_pct=1, max_leverage=1000),
                       BacktestConfig(10_000, spread=0.0))
    assert res.trades[0].reason == "stop loss" and res.trades[0].pnl == pytest.approx(-100)


@pytest.mark.parametrize("name", ["trend_pullback", "breakout"])
def test_strategies_on_synthetic_data_are_deterministic(name):
    data = generate_candles("XAUUSD", 3000, 900, seed=3)
    a = run_backtest(data, build_strategy(name), GOLD)
    b = run_backtest(data, build_strategy(name), GOLD)
    assert a.stats == b.stats and a.stats["trades"] > 5
    assert all(math.isfinite(t.pnl) for t in a.trades)
    # risk per trade is bounded: no loss is (much) bigger than 0.5% of the running equity + spread costs
    assert min(t.pnl for t in a.trades) > -0.01 * a.stats["final_equity"] * 2


def test_load_csv_mt5_export(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\n"
                 "2024.01.02\t00:15:00\t2063.1\t2065\t2062\t2064.5\t120\n"
                 "2024.01.02\t00:00:00\t2062\t2064\t2061\t2063.1\t100\n")
    cs = load_csv(p)
    assert [c.close for c in cs] == [2063.1, 2064.5]
    assert cs[0].ts == int(datetime(2024, 1, 2, tzinfo=timezone.utc).timestamp())
    q = tmp_path / "y.csv"
    q.write_text("ts,open,high,low,close,volume\n1700000000000,1,2,0.5,1.5,3\n")
    assert load_csv(q)[0].ts == 1_700_000_000
