from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1

    def opposite(self) -> "Side":
        return Side.SELL if self is Side.BUY else Side.BUY


@dataclass(frozen=True)
class Candle:
    ts: int  # unix seconds, open time of the bar
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class InstrumentSpec:
    """Trading parameters of a symbol on the broker side.

    qty is always expressed in broker units (MT5 lots, or Bybit contracts);
    ``contract_size`` converts one unit into ounces so PnL = move * qty * contract_size.
    """

    symbol: str
    contract_size: float
    min_qty: float
    qty_step: float
    max_qty: float = 1e9
    price_step: float = 0.01


@dataclass
class Signal:
    action: str  # "open" | "close"
    side: Side | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    reason: str = ""


@dataclass
class Position:
    id: str
    symbol: str
    side: Side
    qty: float
    entry_price: float
    stop_loss: float | None = None
    take_profit: float | None = None
    opened_ts: int = 0
    contract_size: float = 1.0

    def unrealized(self, price: float) -> float:
        return (price - self.entry_price) * self.side.sign * self.qty * self.contract_size

    def to_dict(self) -> dict:
        d = asdict(self)
        d["side"] = self.side.value
        return d


@dataclass
class OrderResult:
    ok: bool
    order_id: str = ""
    price: float = 0.0
    qty: float = 0.0
    message: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class Trade:
    symbol: str
    side: Side
    qty: float
    entry_price: float
    exit_price: float
    entry_ts: int
    exit_ts: int
    pnl: float
    reason: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["side"] = self.side.value
        return d
