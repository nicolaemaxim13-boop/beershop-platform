from __future__ import annotations

from ..config import Settings
from .base import Broker, BrokerError


def build_broker(settings: Settings) -> Broker:
    if settings.broker == "paper":
        from .paper import PaperBroker, SyntheticFeed

        if settings.paper_feed == "bybit":
            from .bybit_v5 import BybitV5Broker

            feed = BybitV5Broker(settings, public_only=True)
        else:
            feed = SyntheticFeed()
        return PaperBroker(feed, equity=settings.paper_equity)

    if not settings.live_confirm:
        raise BrokerError(
            f"broker={settings.broker!r} trades real/exchange accounts. Set GOLDBOT_LIVE_CONFIRM=yes to acknowledge."
        )
    if settings.broker == "mt5":
        from .mt5 import MT5Broker

        return MT5Broker(settings)
    if settings.broker == "bybit":
        from .bybit_v5 import BybitV5Broker

        return BybitV5Broker(settings)
    raise BrokerError(f"unknown broker {settings.broker!r} (paper | mt5 | bybit)")
