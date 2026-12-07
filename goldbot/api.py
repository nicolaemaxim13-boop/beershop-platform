"""FastAPI platform: control panel API + static dashboard."""
from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
from dataclasses import fields
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .backtest import BacktestConfig, run_backtest
from .brokers import Broker, build_broker
from .brokers.paper import DEFAULT_SPECS, DEFAULT_SPREAD
from .config import Settings, timeframe_seconds
from .data import generate_candles, metal_of
from .engine import BotEngine, EngineConfig
from .models import InstrumentSpec
from .risk import RiskConfig
from .storage import Journal
from .strategies import STRATEGIES, build_strategy

WEB = Path(__file__).parent / "web"


class RiskIn(BaseModel):
    risk_per_trade_pct: float = Field(0.5, gt=0, le=5)
    max_daily_loss_pct: float = Field(2.0, gt=0, le=50)
    max_open_positions: int = Field(2, ge=1, le=10)
    max_leverage: float = Field(10.0, gt=0, le=500)
    max_spread_pct: float = Field(0.05, gt=0, le=5)
    trading_hours_utc: tuple[int, int] = (1, 20)
    trade_weekends: bool = False


class ConfigIn(BaseModel):
    symbols: dict[str, bool]
    strategy: str
    strategy_params: dict = {}
    risk: RiskIn = RiskIn()


class BacktestIn(BaseModel):
    symbol: str = "XAUUSD"
    strategy: str = "trend_pullback"
    strategy_params: dict = {}
    risk: RiskIn = RiskIn()
    source: Literal["synthetic", "broker"] = "synthetic"
    bars: int = Field(5000, ge=300, le=50_000)
    timeframe: str = "15m"
    initial_equity: float = Field(10_000, gt=0)
    spread: float | None = Field(None, ge=0)
    commission_per_lot: float = Field(0.0, ge=0)
    seed: int = 7


def create_app(settings: Settings | None = None, broker: Broker | None = None, journal: Journal | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    broker = broker or build_broker(settings)
    journal = journal or Journal(settings.db_path)
    if broker.is_live and not settings.api_token:
        raise RuntimeError("GOLDBOT_API_TOKEN is required when trading a live broker")
    broker.connect()
    engine = BotEngine(settings, broker, journal)
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if engine.running:
            engine.stop()
        broker.close()

    app = FastAPI(title="GoldBot — Bybit TradFi XAUUSD/XAGUSD", version="0.1.0", lifespan=lifespan)
    app.state.engine = engine

    def auth(authorization: str = Header(""), x_goldbot_token: str = Header("")) -> None:
        if not settings.api_token:
            return
        given = x_goldbot_token or authorization.removeprefix("Bearer ").strip()
        if not hmac.compare_digest(given.encode(), settings.api_token.encode()):
            raise HTTPException(401, "invalid token")

    def bsym(logical: str) -> str:
        if logical not in settings.symbol_map:
            raise HTTPException(404, f"unknown symbol {logical}; configured: {list(settings.symbol_map)}")
        return settings.symbol_map[logical]

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    def health():
        return {"ok": True, "broker": broker.name, "auth": bool(settings.api_token)}

    @app.get("/api/status", dependencies=[Depends(auth)])
    def status():
        return engine.status()

    @app.post("/api/bot/start", dependencies=[Depends(auth)])
    def start():
        engine.start()
        return engine.status()

    @app.post("/api/bot/stop", dependencies=[Depends(auth)])
    def stop():
        engine.stop()
        return engine.status()

    @app.post("/api/bot/flatten", dependencies=[Depends(auth)])
    def flatten():
        return {"closed": engine.flatten(), "status": engine.status()}

    @app.post("/api/bot/step", dependencies=[Depends(auth)])
    def step():
        engine.step()
        return engine.status()

    @app.get("/api/strategies", dependencies=[Depends(auth)])
    def strategies():
        return {name: {f.name: f.default for f in fields(p)} for name, (_, p) in STRATEGIES.items()}

    @app.get("/api/config", dependencies=[Depends(auth)])
    def get_config():
        return engine.config.to_dict()

    @app.put("/api/config", dependencies=[Depends(auth)])
    def put_config(body: ConfigIn):
        unknown = set(body.symbols) - set(settings.symbol_map)
        if unknown:
            raise HTTPException(400, f"unknown symbols {sorted(unknown)}")
        try:
            cfg = EngineConfig.from_dict(body.model_dump())
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e)) from e
        engine.update_config(cfg)
        return cfg.to_dict()

    @app.get("/api/candles/{symbol}", dependencies=[Depends(auth)])
    def candles(symbol: str, limit: int = 300, timeframe: str | None = None):
        tf = timeframe or settings.timeframe
        timeframe_seconds(tf)
        rows = broker.get_candles(bsym(symbol), tf, min(max(limit, 10), 1000))
        bid, ask = broker.get_quote(bsym(symbol))
        return {"symbol": symbol, "broker_symbol": bsym(symbol), "timeframe": tf, "bid": bid, "ask": ask,
                "candles": [c.to_dict() for c in rows]}

    @app.get("/api/events", dependencies=[Depends(auth)])
    def events(limit: int = 100):
        return journal.events(min(limit, 1000))

    @app.get("/api/orders", dependencies=[Depends(auth)])
    def orders(limit: int = 100):
        return journal.orders(min(limit, 1000))

    @app.get("/api/equity", dependencies=[Depends(auth)])
    def equity():
        return journal.equity_curve()

    @app.get("/api/paper/trades", dependencies=[Depends(auth)])
    def paper_trades():
        return [t.to_dict() for t in reversed(getattr(broker, "trades", []))]

    @app.post("/api/backtest", dependencies=[Depends(auth)])
    def backtest(body: BacktestIn):
        try:
            strat = build_strategy(body.strategy, body.strategy_params)
            tf = timeframe_seconds(body.timeframe)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        metal = metal_of(body.symbol)
        if body.source == "broker":
            data = broker.get_candles(bsym(body.symbol), body.timeframe, body.bars)
            spec = broker.get_spec(bsym(body.symbol))
        else:
            data = generate_candles(body.symbol, body.bars, tf, seed=body.seed)
            spec = InstrumentSpec(body.symbol, **DEFAULT_SPECS[metal])
        if len(data) < strat.warmup() + 10:
            raise HTTPException(400, f"not enough candles ({len(data)}) for warmup {strat.warmup()}")
        risk = RiskConfig(**{**body.risk.model_dump(), "trading_hours_utc": tuple(body.risk.trading_hours_utc)})
        cfg = BacktestConfig(body.initial_equity, DEFAULT_SPREAD[metal] if body.spread is None else body.spread,
                             commission_per_lot=body.commission_per_lot)
        res = run_backtest(data, strat, spec, risk, cfg, body.symbol)
        out = res.to_dict()
        out["candles"] = len(data)
        out["spec"] = spec.__dict__
        return out

    return app
