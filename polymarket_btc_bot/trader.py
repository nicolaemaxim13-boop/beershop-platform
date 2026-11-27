"""Виконання ордерів: паперовий (DRY_RUN) або реальний через py-clob-client."""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Optional

from .config import Config

log = logging.getLogger("trader")


@dataclass
class Fill:
    ok: bool
    shares: float
    price: float
    order_id: str = ""
    error: str = ""


def shares_for_stake(stake_usd: float, price: float, min_shares: float) -> float:
    """Ціле число акцій на суму stake (ціле — щоб уникнути помилок точності біржі)."""
    if price <= 0:
        return 0.0
    shares = math.floor(stake_usd / price)
    return float(shares) if shares >= min_shares else 0.0


class PaperTrader:
    def buy(self, token_id: str, price: float, shares: float) -> Fill:
        log.info("[PAPER] BUY %.0f @ %.3f (token %s…)", shares, price, token_id[:10])
        return Fill(True, shares, price, order_id="paper")


class LiveTrader:
    def __init__(self, cfg: Config):
        from py_clob_client.client import ClobClient

        self.client = ClobClient(
            cfg.clob_url,
            key=cfg.private_key,
            chain_id=cfg.chain_id,
            signature_type=cfg.signature_type,
            funder=cfg.funder or None,
        )
        self.client.set_api_creds(self.client.create_or_derive_api_creds())
        log.info("Підключено до Polymarket CLOB (live)")

    def buy(self, token_id: str, price: float, shares: float) -> Fill:
        """Лімітний FOK-ордер по ціні best ask: або виконується повністю, або скасовується.
        Так ми ніколи не купимо дорожче, ніж бачила стратегія."""
        from py_clob_client.clob_types import OrderArgs, OrderType
        from py_clob_client.order_builder.constants import BUY

        try:
            signed = self.client.create_order(
                OrderArgs(token_id=token_id, price=round(price, 3), size=shares, side=BUY)
            )
            resp = self.client.post_order(signed, OrderType.FOK) or {}
        except Exception as e:  # мережа, відмова біржі тощо
            return Fill(False, 0, price, error=str(e))
        ok = bool(resp.get("success")) and not resp.get("errorMsg")
        return Fill(ok, shares if ok else 0, price, resp.get("orderID", ""), resp.get("errorMsg", ""))


def make_trader(cfg: Config):
    return PaperTrader() if cfg.dry_run else LiveTrader(cfg)
