from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import Candle, InstrumentSpec, OrderResult, Position, Side


class BrokerError(RuntimeError):
    pass


class Broker(ABC):
    """Uniform interface over Bybit TradFi (MT5), Bybit V5 and the paper simulator.

    All symbols passed here are *broker* symbols; the engine maps logical names (XAUUSD) via settings.
    ``get_candles`` returns closed and the currently forming bar, oldest first.
    """

    name = "base"
    is_live = True

    def connect(self) -> None:  # pragma: no cover - trivial
        pass

    def close(self) -> None:  # pragma: no cover - trivial
        pass

    @abstractmethod
    def get_candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]: ...

    @abstractmethod
    def get_quote(self, symbol: str) -> tuple[float, float]: ...

    @abstractmethod
    def get_spec(self, symbol: str) -> InstrumentSpec: ...

    @abstractmethod
    def get_equity(self) -> float: ...

    @abstractmethod
    def get_positions(self, symbol: str | None = None) -> list[Position]: ...

    @abstractmethod
    def market_order(
        self, symbol: str, side: Side, qty: float, stop_loss: float | None, take_profit: float | None, comment: str = ""
    ) -> OrderResult: ...

    @abstractmethod
    def close_position(self, position: Position, comment: str = "") -> OrderResult: ...
