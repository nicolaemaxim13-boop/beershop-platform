"""CLI: python -m goldbot {serve,backtest,step}"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from .backtest import BacktestConfig, run_backtest
from .brokers.paper import DEFAULT_SPECS, DEFAULT_SPREAD
from .config import timeframe_seconds
from .data import generate_candles, load_csv, metal_of
from .models import InstrumentSpec
from .risk import RiskConfig
from .strategies import STRATEGIES, build_strategy


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="goldbot", description="Bybit TradFi XAUUSD/XAGUSD bot")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the web platform + bot engine")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8800)

    b = sub.add_parser("backtest", help="backtest a strategy on CSV or synthetic data")
    b.add_argument("--symbol", default="XAUUSD")
    b.add_argument("--strategy", default="trend_pullback", choices=sorted(STRATEGIES))
    b.add_argument("--params", default="{}", help='JSON, e.g. \'{"ema_fast": 34}\'')
    b.add_argument("--csv", help="OHLC CSV (e.g. exported from MT5)")
    b.add_argument("--bars", type=int, default=8000)
    b.add_argument("--timeframe", default="15m")
    b.add_argument("--equity", type=float, default=10_000)
    b.add_argument("--risk", type=float, default=0.5, help="risk per trade, %%")
    b.add_argument("--spread", type=float)
    b.add_argument("--contract-size", type=float, help="override contract size (oz per lot)")
    b.add_argument("--trades", action="store_true", help="print every trade")

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(), host=args.host, port=args.port)
        return 0

    metal = metal_of(args.symbol)
    data = load_csv(args.csv) if args.csv else generate_candles(args.symbol, args.bars, timeframe_seconds(args.timeframe))
    spec_kw = dict(DEFAULT_SPECS[metal])
    if args.contract_size:
        spec_kw["contract_size"] = args.contract_size
    res = run_backtest(data, build_strategy(args.strategy, json.loads(args.params)),
                       InstrumentSpec(args.symbol, **spec_kw), RiskConfig(risk_per_trade_pct=args.risk),
                       BacktestConfig(args.equity, DEFAULT_SPREAD[metal] if args.spread is None else args.spread),
                       args.symbol)
    if args.trades:
        for t in res.trades:
            print(json.dumps(t.to_dict()))
    print(json.dumps(res.stats, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
