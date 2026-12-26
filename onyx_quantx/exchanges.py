"""Public market-data adapters only. No private endpoints or order methods."""
import math
import time

import ccxt


TIMEFRAME_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


def _number(value, label, *, allow_zero=False):
    if isinstance(value, bool):
        raise ValueError(f"{label} must be numeric")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be numeric") from exc
    if not math.isfinite(number) or number < 0 or (number == 0 and not allow_zero):
        raise ValueError(f"{label} must be finite and positive")
    return number


class Venue:
    def __init__(self, name, timeout_ms=12_000):
        if name not in {"coinbase", "bingx"}:
            raise ValueError("unsupported venue")
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or timeout_ms <= 0:
            raise ValueError("timeout_ms must be a positive integer")
        self.name = name
        self.client = getattr(ccxt, name)({
            "enableRateLimit": True,
            "timeout": timeout_ms,
        })

    def _call(self, method, *args, **kwargs):
        operation = getattr(self.client, method)
        for attempt in range(3):
            try:
                return operation(*args, **kwargs)
            except (ccxt.NetworkError, ccxt.ExchangeNotAvailable,
                    ccxt.RequestTimeout):
                if attempt == 2:
                    raise
                time.sleep(0.25 * (2 ** attempt))

    def markets(self):
        return self._call("load_markets")

    def snapshot(self, symbol, timeframe="1m", limit=120):
        if timeframe not in TIMEFRAME_MS:
            raise ValueError("unsupported timeframe")
        market = self.client.market(symbol)
        ticker = self._call("fetch_ticker", symbol)
        book = self._call("fetch_order_book", symbol, limit=20)
        candles = self._call("fetch_ohlcv", symbol, timeframe, limit=limit)

        ticker_timestamp = _number(
            ticker.get("timestamp"), "ticker timestamp"
        )
        age = time.time() * 1000 - ticker_timestamp
        if age < -5_000:
            raise ValueError("ticker timestamp is in the future")
        if age > 30_000:
            raise ValueError(f"stale ticker: {age:.0f}ms")

        book_timestamp = _number(book.get("timestamp"), "order book timestamp")
        book_age = time.time() * 1000 - book_timestamp
        if book_age < -5_000 or book_age > 30_000:
            raise ValueError(f"stale or future order book: {book_age:.0f}ms")

        bids = book.get("bids") or []
        asks = book.get("asks") or []
        if not bids or not asks:
            raise ValueError("order book is empty")
        for levels, label in ((bids, "bid"), (asks, "ask")):
            previous = None
            for level in levels:
                if len(level) < 2:
                    raise ValueError(f"malformed {label} level")
                price = _number(level[0], f"{label} price")
                _number(level[1], f"{label} amount")
                if previous is not None and (
                    (label == "bid" and price > previous)
                    or (label == "ask" and price < previous)
                ):
                    raise ValueError(f"unsorted {label} order book")
                previous = price

        if float(asks[0][0]) < float(bids[0][0]):
            raise ValueError("crossed order book")

        bid = _number(ticker.get("bid") or bids[0][0], "best bid")
        ask = _number(ticker.get("ask") or asks[0][0], "best ask")
        last = _number(ticker.get("last"), "last price")
        if ask < bid:
            raise ValueError("invalid/crossed best quote")
        if len(candles) < 60:
            raise ValueError("insufficient candle history")
        self._validate_candles(candles, timeframe)

        return {
            "venue": self.name,
            "symbol": symbol,
            "bid": bid,
            "ask": ask,
            "last": last,
            "timestamp_ms": ticker_timestamp,
            "age_ms": max(0.0, age),
            "book": book,
            "candles": candles,
            "market_limits": market.get("limits", {}),
            "precision": market.get("precision", {}),
        }

    @staticmethod
    def _validate_candles(candles, timeframe):
        duration = TIMEFRAME_MS[timeframe]
        previous_timestamp = None
        for row in candles:
            if len(row) < 6:
                raise ValueError("malformed OHLCV row")
            timestamp = _number(row[0], "candle timestamp", allow_zero=True)
            opening, high, low, close = (
                _number(value, "candle price") for value in row[1:5]
            )
            _number(row[5], "candle volume", allow_zero=True)
            if high < max(opening, low, close) or low > min(opening, high, close):
                raise ValueError("invalid OHLC candle bounds")
            if previous_timestamp is not None and timestamp <= previous_timestamp:
                raise ValueError("candle timestamps must be sorted and unique")
            previous_timestamp = timestamp

        now_ms = time.time() * 1000
        latest_timestamp = float(candles[-1][0])
        if latest_timestamp > now_ms + 5_000:
            raise ValueError("latest candle timestamp is in the future")
        if now_ms - (latest_timestamp + duration) > 3 * duration:
            raise ValueError("stale OHLCV data")
