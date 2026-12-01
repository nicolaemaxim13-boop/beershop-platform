import json
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from goldbot.api import create_app
from goldbot.brokers.bybit_v5 import BybitV5Broker, sign
from goldbot.brokers.mt5 import MT5Broker
from goldbot.brokers.paper import PaperBroker
from goldbot.config import Settings
from goldbot.engine import BotEngine, EngineConfig
from goldbot.models import Candle, Position, Side, Signal
from goldbot.risk import RiskConfig
from goldbot.storage import Journal
from goldbot.strategies import Strategy
from goldbot_fakes import StaticFeed

TF = 900
MONDAY_NOON = 1_764_590_400  # 2025-12-01 12:00 UTC (Monday)


def mk(n, price=2600.0, start=MONDAY_NOON - 50 * TF):
    return [Candle(start + i * TF, price, price + 1, price - 1, price) for i in range(n)]


class AlwaysLong(Strategy):
    name = "always_long"
    params = None

    def __init__(self):
        self.calls = 0

    def warmup(self):
        return 5

    def on_bar(self, candles, position):
        self.calls += 1
        if position is None:
            c = candles[-1].close
            return Signal("open", Side.BUY, c - 10, c + 20, "test")
        return None


def make_engine(now=MONDAY_NOON + 1, **risk):
    s = Settings(symbol_map={"XAUUSD": "XAUUSD"})
    feed = StaticFeed({"XAUUSD": mk(50)})
    broker = PaperBroker(feed, equity=10_000)
    eng = BotEngine(s, broker, Journal(), clock=lambda: now)
    eng.config = EngineConfig(symbols={"XAUUSD": True}, risk=RiskConfig(**risk))
    eng.guard.cfg = eng.config.risk
    eng.strategy = AlwaysLong()
    return eng, broker, feed


def test_engine_opens_once_per_closed_bar_with_risk_sizing():
    eng, broker, _ = make_engine(risk_per_trade_pct=1.0)
    eng.step()
    eng.step()  # same closed bar -> strategy not re-run
    assert eng.strategy.calls == 1
    [p] = broker.get_positions()
    # risk $100 / ($10 stop * 100 oz) = 0.1 lot; SL shifted to the ask fill
    assert p.qty == pytest.approx(0.1) and p.entry_price == pytest.approx(2600.1)
    assert p.stop_loss == pytest.approx(2590.1) and p.take_profit == pytest.approx(2620.1)
    orders = eng.journal.orders()
    assert len(orders) == 1 and orders[0]["ok"] == 1


def test_engine_ignores_forming_bar():
    # the last candle opens at MONDAY_NOON - TF and closes at MONDAY_NOON; one second earlier it is still forming
    eng, _, _ = make_engine(now=MONDAY_NOON - 1)
    eng.step()
    assert eng.last_bar["XAUUSD"] == MONDAY_NOON - 2 * TF


def test_engine_respects_daily_halt_hours_and_max_positions():
    eng, broker, _ = make_engine()
    eng.guard.update(10_000, datetime.fromtimestamp(MONDAY_NOON, timezone.utc))
    eng.guard.halted = True
    eng.step()
    assert broker.get_positions() == []
    assert "daily loss" in eng.journal.events()[0]["message"]

    eng2, broker2, _ = make_engine(now=MONDAY_NOON + 9 * 3600)  # 21:00 UTC, outside (1, 20)
    eng2.step()
    assert broker2.get_positions() == [] and "trading hours" in eng2.journal.events()[0]["message"]

    eng3, broker3, feed3 = make_engine(max_open_positions=1)
    feed3.bars["XAGUSD"] = mk(50, 31.0)
    broker3.market_order("XAGUSD", Side.SELL, 0.01, None, None)  # occupies the only slot
    eng3.step()
    assert [p.symbol for p in broker3.get_positions()] == ["XAGUSD"]
    assert "max open positions" in eng3.journal.events()[0]["message"]


def test_engine_flatten_and_config_persistence():
    eng, broker, _ = make_engine()
    eng.step()
    assert eng.flatten() == 1 and broker.get_positions() == []
    cfg = EngineConfig.from_dict({"symbols": {"XAUUSD": False}, "strategy": "breakout",
                                  "strategy_params": {"channel": 30}, "risk": {"trading_hours_utc": [0, 24]}})
    eng.update_config(cfg)
    restored = BotEngine(eng.s, broker, eng.journal)
    assert restored.config.strategy == "breakout" and restored.config.risk.trading_hours_utc == (0, 24)
    assert restored.strategy.params.channel == 30


def test_paper_broker_stop_loss_closes_position():
    feed = StaticFeed({"XAUUSD": [Candle(0, 2600, 2601, 2599, 2600)]})
    b = PaperBroker(feed, equity=10_000)
    r = b.market_order("XAUUSD", Side.BUY, 0.1, 2590, 2620)
    pos = b.positions[r.order_id]
    feed.bars["XAUUSD"].append(Candle(pos.opened_ts + 60, 2600, 2600, 2585, 2588))
    assert b.get_positions() == []
    t = b.trades[0]
    assert t.reason == "stop loss" and t.exit_price == 2590
    assert t.pnl == pytest.approx((2590 - 2600.1) * 0.1 * 100)
    assert b.get_equity() == pytest.approx(10_000 + t.pnl)


# --- Bybit V5 ------------------------------------------------------------------------------------
def test_bybit_signing_and_order_payload():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        path = req.url.path
        if path == "/v5/market/instruments-info":
            data = {"list": [{"lotSizeFilter": {"minOrderQty": "0.01", "qtyStep": "0.01", "maxOrderQty": "100"},
                              "priceFilter": {"tickSize": "0.01"}}]}
        elif path == "/v5/market/tickers":
            data = {"list": [{"bid1Price": "2600.1", "ask1Price": "2600.3"}]}
        elif path == "/v5/market/kline":
            data = {"list": [["1700000900000", "2", "3", "1", "2.5", "10", "0"], ["1700000000000", "1", "2", "0.5", "2", "5", "0"]]}
        else:
            data = {"orderId": "abc"}
        return httpx.Response(200, json={"retCode": 0, "retMsg": "OK", "result": data})

    s = Settings(bybit_api_key="KEY", bybit_api_secret="SECRET", bybit_env="testnet")
    b = BybitV5Broker(s, client=httpx.Client(base_url="https://x", transport=httpx.MockTransport(handler)))
    kl = b.get_candles("XAUUSDT", "15m", 2)
    assert [c.ts for c in kl] == [1_700_000_000, 1_700_000_900]
    res = b.market_order("XAUUSDT", Side.BUY, 0.05, 2590.123, 2620.456)
    assert res.ok and res.order_id == "abc"
    order_req = next(r for r in seen if r.url.path == "/v5/order/create")
    body = json.loads(order_req.content)
    assert body["side"] == "Buy" and body["qty"] == "0.05" and body["stopLoss"] == "2590.12"
    assert body["takeProfit"] == "2620.46" and body["category"] == "linear"
    h = order_req.headers
    assert h["X-BAPI-API-KEY"] == "KEY"
    assert h["X-BAPI-SIGN"] == sign("SECRET", h["X-BAPI-TIMESTAMP"], "KEY", order_req.content.decode())


def test_bybit_error_is_reported():
    def handler(req):
        return httpx.Response(200, json={"retCode": 10001, "retMsg": "params error", "result": {}})

    s = Settings(bybit_api_key="K", bybit_api_secret="S")
    b = BybitV5Broker(s, client=httpx.Client(base_url="https://x", transport=httpx.MockTransport(handler)))
    b._specs["XAUUSDT"] = None  # unused: order fails before formatting needs spec
    res = b.close_position(Position("1", "XAUUSDT", Side.BUY, 1, 2600))
    assert not res.ok and "10001" in res.message


# --- MT5 -----------------------------------------------------------------------------------------
class FakeMT5:
    TRADE_ACTION_DEAL, ORDER_TYPE_BUY, ORDER_TYPE_SELL = 1, 0, 1
    POSITION_TYPE_BUY, TRADE_RETCODE_DONE = 0, 10009
    ORDER_TIME_GTC, ORDER_FILLING_IOC, ORDER_FILLING_FOK, ORDER_FILLING_RETURN = 0, 1, 0, 2
    TIMEFRAME_M15 = 15

    def __init__(self):
        self.sent = []

    def symbol_info(self, s):
        return SimpleNamespace(trade_contract_size=100.0, volume_min=0.01, volume_step=0.01, volume_max=100.0,
                               point=0.01, digits=2, filling_mode=2)

    def symbol_info_tick(self, s):
        return SimpleNamespace(bid=2600.0, ask=2600.2)

    def order_send(self, req):
        self.sent.append(req)
        return SimpleNamespace(retcode=10009, order=42, price=req["price"], volume=req["volume"], comment="done")

    def positions_get(self, symbol=None):
        return [SimpleNamespace(ticket=1, symbol="XAUUSD+", type=0, volume=0.1, price_open=2600, sl=2590, tp=0,
                                time=1, magic=777001),
                SimpleNamespace(ticket=2, symbol="XAUUSD+", type=1, volume=1, price_open=2600, sl=0, tp=0, time=1,
                                magic=123)]


def test_mt5_order_and_magic_filter():
    mt5 = FakeMT5()
    b = MT5Broker(Settings(symbol_map={"XAUUSD": "XAUUSD+"}), mt5_module=mt5)
    r = b.market_order("XAUUSD+", Side.SELL, 0.1, 2610.123, 2580.456)
    req = mt5.sent[0]
    assert r.ok and req["type"] == mt5.ORDER_TYPE_SELL and req["price"] == 2600.0
    assert req["sl"] == 2610.12 and req["tp"] == 2580.46 and req["magic"] == 777001
    assert req["type_filling"] == mt5.ORDER_FILLING_IOC
    [p] = b.get_positions("XAUUSD+")  # manual position with other magic is ignored
    assert p.id == "1" and p.take_profit is None and p.contract_size == 100
    b.close_position(p)
    assert mt5.sent[1]["position"] == 1 and mt5.sent[1]["type"] == mt5.ORDER_TYPE_SELL


# --- API -----------------------------------------------------------------------------------------
@pytest.fixture
def client():
    s = Settings(symbol_map={"XAUUSD": "XAUUSD", "XAGUSD": "XAGUSD"}, api_token="secret-token")
    feed = StaticFeed({"XAUUSD": mk(400), "XAGUSD": mk(400, 31.0)})
    app = create_app(s, PaperBroker(feed), Journal())
    with TestClient(app) as c:
        c.headers["X-Goldbot-Token"] = "secret-token"
        yield c


def test_api_auth_status_config_backtest(client):
    assert client.get("/api/health").json()["ok"]
    assert client.get("/api/status", headers={"X-Goldbot-Token": "bad"}).status_code == 401
    st = client.get("/api/status").json()
    assert st["broker"] == "paper" and st["live"] is False and not st["running"]
    assert "XAUUSD" in client.get("/").text or client.get("/").status_code == 200

    cfg = st["config"]
    cfg["strategy"] = "breakout"
    cfg["strategy_params"] = {"channel": 25}
    assert client.put("/api/config", json=cfg).status_code == 200
    assert client.get("/api/config").json()["strategy_params"] == {"channel": 25}
    cfg["strategy_params"] = {"nope": 1}
    assert client.put("/api/config", json=cfg).status_code == 400
    cfg["symbols"] = {"BTCUSD": True}
    assert client.put("/api/config", json=cfg).status_code == 400

    c = client.get("/api/candles/XAUUSD?limit=50").json()
    assert len(c["candles"]) == 50 and c["ask"] > c["bid"]
    assert client.get("/api/candles/EURUSD").status_code == 404

    bt = client.post("/api/backtest", json={"symbol": "XAGUSD", "bars": 2000, "strategy": "trend_pullback"}).json()
    assert bt["stats"]["trades"] >= 0 and bt["spec"]["contract_size"] == 5000

    assert client.post("/api/bot/step").status_code == 200
    assert client.post("/api/bot/flatten").json()["closed"] == 0


def test_live_broker_requires_confirmation_and_token():
    from goldbot.brokers import BrokerError, build_broker

    with pytest.raises(BrokerError):
        build_broker(Settings(broker="bybit"))

    class Live(PaperBroker):
        is_live = True

    with pytest.raises(RuntimeError):
        create_app(Settings(), Live(StaticFeed({})), Journal())
