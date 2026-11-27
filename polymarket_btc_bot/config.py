"""Конфігурація бота з env-змінних (.env)."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "y", "on"}


def _float(name: str, default: float) -> float:
    v = os.getenv(name)
    return float(v) if v not in (None, "") else default


def _int(name: str, default: int) -> int:
    v = os.getenv(name)
    return int(v) if v not in (None, "") else default


@dataclass
class Config:
    dry_run: bool = True
    private_key: str = ""
    funder: str = ""
    signature_type: int = 1

    min_edge: float = 0.05
    entry_min_sec: int = 15
    entry_max_sec: int = 150
    max_price: float = 0.92
    min_price: float = 0.10
    vol_multiplier: float = 1.25
    taker_fee_rate: float = 0.03

    stake_usd: float = 5.0
    min_shares: float = 5.0
    max_trades_per_window: int = 1
    daily_loss_limit_usd: float = 25.0
    kill_switch_file: str = "STOP"

    poll_seconds: float = 1.0
    trades_csv: str = "trades.csv"

    gamma_url: str = "https://gamma-api.polymarket.com"
    clob_url: str = "https://clob.polymarket.com"
    chain_id: int = 137

    @classmethod
    def from_env(cls) -> "Config":
        try:
            from dotenv import load_dotenv

            load_dotenv()
        except ImportError:
            pass
        return cls(
            dry_run=_bool("DRY_RUN", True),
            private_key=os.getenv("POLY_PRIVATE_KEY", ""),
            funder=os.getenv("POLY_FUNDER", ""),
            signature_type=_int("POLY_SIGNATURE_TYPE", 1),
            min_edge=_float("MIN_EDGE", 0.05),
            entry_min_sec=_int("ENTRY_MIN_SEC", 15),
            entry_max_sec=_int("ENTRY_MAX_SEC", 150),
            max_price=_float("MAX_PRICE", 0.92),
            min_price=_float("MIN_PRICE", 0.10),
            vol_multiplier=_float("VOL_MULTIPLIER", 1.25),
            taker_fee_rate=_float("TAKER_FEE_RATE", 0.03),
            stake_usd=_float("STAKE_USD", 5.0),
            min_shares=_float("MIN_SHARES", 5.0),
            max_trades_per_window=_int("MAX_TRADES_PER_WINDOW", 1),
            daily_loss_limit_usd=_float("DAILY_LOSS_LIMIT_USD", 25.0),
            kill_switch_file=os.getenv("KILL_SWITCH_FILE", "STOP"),
            poll_seconds=_float("POLL_SECONDS", 1.0),
            trades_csv=os.getenv("TRADES_CSV", "trades.csv"),
        )

    def validate(self) -> None:
        if not self.dry_run and not self.private_key:
            raise ValueError("DRY_RUN=false потребує POLY_PRIVATE_KEY")
        if self.entry_min_sec >= self.entry_max_sec:
            raise ValueError("ENTRY_MIN_SEC має бути менше ENTRY_MAX_SEC")
        if not 0 < self.min_price < self.max_price < 1:
            raise ValueError("Потрібно 0 < MIN_PRICE < MAX_PRICE < 1")
