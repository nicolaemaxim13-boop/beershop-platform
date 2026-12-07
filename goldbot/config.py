"""Runtime configuration loaded from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass
class Settings:
    broker: str = "paper"  # paper | mt5 | bybit
    # logical symbol -> broker symbol. Bybit TradFi MT5 symbols may carry a suffix (e.g. "XAUUSD+", "XAUUSD.s");
    # check the Market Watch of your MT5 terminal and set GOLDBOT_SYMBOL_MAP accordingly.
    symbol_map: dict[str, str] = field(default_factory=lambda: {"XAUUSD": "XAUUSD", "XAGUSD": "XAGUSD"})
    timeframe: str = "15m"
    poll_seconds: float = 10.0
    db_path: str = "goldbot.db"
    api_token: str = ""
    live_confirm: bool = False
    paper_equity: float = 10_000.0
    paper_feed: str = "synthetic"  # synthetic | bybit
    # MT5
    mt5_login: int = 0
    mt5_password: str = ""
    mt5_server: str = ""
    mt5_path: str = ""
    mt5_magic: int = 777001
    # Bybit V5
    bybit_api_key: str = ""
    bybit_api_secret: str = ""
    bybit_env: str = "testnet"  # mainnet | testnet | demo
    bybit_category: str = "linear"

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls()
        s.broker = _env("GOLDBOT_BROKER", s.broker).lower()
        raw_map = _env("GOLDBOT_SYMBOL_MAP")
        if raw_map:
            s.symbol_map = dict(item.split("=", 1) for item in raw_map.split(",") if "=" in item)
        s.timeframe = _env("GOLDBOT_TIMEFRAME", s.timeframe)
        s.poll_seconds = float(_env("GOLDBOT_POLL_SECONDS", str(s.poll_seconds)))
        s.db_path = _env("GOLDBOT_DB", s.db_path)
        s.api_token = _env("GOLDBOT_API_TOKEN")
        s.live_confirm = _env("GOLDBOT_LIVE_CONFIRM").lower() == "yes"
        s.paper_equity = float(_env("GOLDBOT_PAPER_EQUITY", str(s.paper_equity)))
        s.paper_feed = _env("GOLDBOT_PAPER_FEED", s.paper_feed).lower()
        s.mt5_login = int(_env("MT5_LOGIN", "0") or 0)
        s.mt5_password = _env("MT5_PASSWORD")
        s.mt5_server = _env("MT5_SERVER")
        s.mt5_path = _env("MT5_PATH")
        s.mt5_magic = int(_env("MT5_MAGIC", str(s.mt5_magic)))
        s.bybit_api_key = _env("BYBIT_API_KEY")
        s.bybit_api_secret = _env("BYBIT_API_SECRET")
        s.bybit_env = _env("BYBIT_ENV", s.bybit_env).lower()
        s.bybit_category = _env("BYBIT_CATEGORY", s.bybit_category)
        return s


TIMEFRAME_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}


def timeframe_seconds(tf: str) -> int:
    try:
        return TIMEFRAME_SECONDS[tf]
    except KeyError:
        raise ValueError(f"unsupported timeframe {tf!r}; use one of {list(TIMEFRAME_SECONDS)}") from None
