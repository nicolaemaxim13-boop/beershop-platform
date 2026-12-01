"""Bybit V5 REST connector (precious-metal perpetuals, e.g. XAUUSDT / XAGUSDT, category=linear).

Use this when your gold/silver product is a Bybit perpetual contract rather than an MT5 CFD. Symbol names and
category are configurable (GOLDBOT_SYMBOL_MAP, BYBIT_CATEGORY) — check the instrument list in your account.
Also used in public (no-key) mode as a real price feed for the paper broker.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import httpx

from ..config import Settings
from ..models import Candle, InstrumentSpec, OrderResult, Position, Side
from .base import Broker, BrokerError

HOSTS = {"mainnet": "https://api.bybit.com", "testnet": "https://api-testnet.bybit.com",
         "demo": "https://api-demo.bybit.com"}
_INTERVAL = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "240", "1d": "D"}
RECV_WINDOW = "5000"


def sign(secret: str, ts: str, api_key: str, payload: str) -> str:
    return hmac.new(secret.encode(), f"{ts}{api_key}{RECV_WINDOW}{payload}".encode(), hashlib.sha256).hexdigest()


class BybitV5Broker(Broker):
    name = "bybit"

    def __init__(self, settings: Settings, public_only: bool = False, client: httpx.Client | None = None):
        self.s = settings
        self.public_only = public_only
        host = HOSTS["mainnet"] if public_only else HOSTS.get(settings.bybit_env)
        if host is None:
            raise BrokerError(f"BYBIT_ENV must be one of {list(HOSTS)}")
        if not public_only and not (settings.bybit_api_key and settings.bybit_api_secret):
            raise BrokerError("BYBIT_API_KEY / BYBIT_API_SECRET are required")
        self.http = client or httpx.Client(base_url=host, timeout=10.0)
        self._specs: dict[str, InstrumentSpec] = {}

    # --- transport -----------------------------------------------------------------------------
    def _request(self, method: str, path: str, params: dict | None = None, auth: bool = False) -> dict:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {}
        if method == "GET":
            payload = urlencode(params)
            kwargs = {"params": params}
        else:
            payload = json.dumps(params, separators=(",", ":"))
            kwargs = {"content": payload}
            headers["Content-Type"] = "application/json"
        if auth:
            if self.public_only:
                raise BrokerError("private endpoint in public-only mode")
            ts = str(int(time.time() * 1000))
            headers.update({
                "X-BAPI-API-KEY": self.s.bybit_api_key, "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": RECV_WINDOW,
                "X-BAPI-SIGN": sign(self.s.bybit_api_secret, ts, self.s.bybit_api_key, payload),
            })
        r = self.http.request(method, path, headers=headers, **kwargs)
        r.raise_for_status()
        data = r.json()
        if data.get("retCode") != 0:
            raise BrokerError(f"Bybit {path}: {data.get('retCode')} {data.get('retMsg')}")
        return data.get("result") or {}

    @property
    def cat(self) -> str:
        return self.s.bybit_category

    # --- market data ---------------------------------------------------------------------------
    def get_candles(self, symbol, timeframe, limit):
        res = self._request("GET", "/v5/market/kline", {"category": self.cat, "symbol": symbol,
                                                         "interval": _INTERVAL[timeframe], "limit": min(limit, 1000)})
        rows = sorted(res.get("list", []), key=lambda x: int(x[0]))  # Bybit returns newest first
        return [Candle(int(r[0]) // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])) for r in rows]

    def get_quote(self, symbol):
        res = self._request("GET", "/v5/market/tickers", {"category": self.cat, "symbol": symbol})
        t = (res.get("list") or [None])[0]
        if not t:
            raise BrokerError(f"no ticker for {symbol}")
        return float(t["bid1Price"]), float(t["ask1Price"])

    def get_spec(self, symbol):
        if symbol not in self._specs:
            res = self._request("GET", "/v5/market/instruments-info", {"category": self.cat, "symbol": symbol})
            i = (res.get("list") or [None])[0]
            if not i:
                raise BrokerError(f"instrument {symbol} not found in category {self.cat}")
            lot, pf = i["lotSizeFilter"], i["priceFilter"]
            self._specs[symbol] = InstrumentSpec(symbol, 1.0, float(lot["minOrderQty"]), float(lot["qtyStep"]),
                                                 float(lot.get("maxMktOrderQty") or lot["maxOrderQty"]),
                                                 float(pf["tickSize"]))
        return self._specs[symbol]

    # --- account -------------------------------------------------------------------------------
    def get_equity(self):
        res = self._request("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"}, auth=True)
        acc = (res.get("list") or [{}])[0]
        return float(acc.get("totalEquity") or 0.0)

    def get_positions(self, symbol=None):
        params = {"category": self.cat}
        if symbol:
            params["symbol"] = symbol
        else:
            params["settleCoin"] = "USDT"
        res = self._request("GET", "/v5/position/list", params, auth=True)
        out = []
        for p in res.get("list", []):
            size = float(p.get("size") or 0)
            if size <= 0:
                continue
            out.append(Position(f"{p['symbol']}:{p['side']}", p["symbol"], Side.BUY if p["side"] == "Buy" else Side.SELL,
                                size, float(p["avgPrice"]), float(p.get("stopLoss") or 0) or None,
                                float(p.get("takeProfit") or 0) or None, int(p.get("createdTime", 0)) // 1000, 1.0))
        return out

    def _fmt(self, symbol: str, price: float | None) -> str | None:
        if price is None:
            return None
        step = self.get_spec(symbol).price_step
        decimals = max(0, len(f"{step:.10f}".rstrip("0").split(".")[1]))
        return f"{round(round(price / step) * step, decimals):.{decimals}f}"

    def market_order(self, symbol, side, qty, stop_loss, take_profit, comment=""):
        body = {"category": self.cat, "symbol": symbol, "side": "Buy" if side is Side.BUY else "Sell",
                "orderType": "Market", "qty": _num(qty), "stopLoss": self._fmt(symbol, stop_loss),
                "takeProfit": self._fmt(symbol, take_profit), "tpslMode": "Full" if (stop_loss or take_profit) else None,
                "orderLinkId": f"gb-{int(time.time() * 1000)}"}
        try:
            res = self._request("POST", "/v5/order/create", body, auth=True)
        except BrokerError as e:
            return OrderResult(False, message=str(e))
        bid, ask = self.get_quote(symbol)
        return OrderResult(True, res.get("orderId", ""), ask if side is Side.BUY else bid, qty, "submitted", res)

    def close_position(self, position, comment=""):
        body = {"category": self.cat, "symbol": position.symbol,
                "side": "Sell" if position.side is Side.BUY else "Buy", "orderType": "Market",
                "qty": _num(position.qty), "reduceOnly": True}
        try:
            res = self._request("POST", "/v5/order/create", body, auth=True)
        except BrokerError as e:
            return OrderResult(False, message=str(e))
        return OrderResult(True, res.get("orderId", ""), 0.0, position.qty, "close submitted", res)


def _num(x: float) -> str:
    return f"{x:.8f}".rstrip("0").rstrip(".")
