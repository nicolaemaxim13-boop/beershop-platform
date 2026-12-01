from goldbot.models import Candle


class StaticFeed:
    """Feed with a fixed candle list per symbol; tests mutate ``bars`` to move the market."""

    name = "static"

    def __init__(self, bars: dict[str, list[Candle]], spread: float = 0.2):
        self.bars, self.spread = bars, spread

    def get_candles(self, symbol, timeframe, limit):
        return self.bars[symbol][-limit:]

    def get_quote(self, symbol):
        c = self.bars[symbol][-1].close
        return c - self.spread / 2, c + self.spread / 2
