"""BingX USDT perpetual market-data adapter."""
import math
import time
from decimal import Decimal

import ccxt

TIMEFRAME_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}
MARKET_METADATA_TTL_SECONDS = 300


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
        if name != "bingx":
            raise ValueError("only BingX USDT perpetual markets are supported")
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or timeout_ms <= 0:
            raise ValueError("timeout_ms must be a positive integer")
        self.name = name
        self.client = getattr(ccxt, name)({
            "enableRateLimit": True,
            "timeout": timeout_ms,
            "options": {"defaultType": "swap"},
        })
        self._markets = None
        self._markets_loaded_at = None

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
        now = time.monotonic()
        if (
            self._markets is None
            or self._markets_loaded_at is None
            or now - self._markets_loaded_at >= MARKET_METADATA_TTL_SECONDS
        ):
            reload = self._markets is not None
            self._markets = self._call(
                "load_markets", **({"reload": True} if reload else {})
            )
            self._markets_loaded_at = now
        return self._markets

    def perpetual_symbols(self):
        """Discover active linear USDT-settled perpetuals from exchange metadata."""
        markets = self.markets()
        return sorted(
            symbol for symbol, market in markets.items()
            if market.get("active") is True
            and market.get("swap") is True
            and market.get("linear") is True
            and market.get("settle") == "USDT"
        )

    def scan_perpetuals(self, min_quote_volume=1_000_000, max_spread_bps=20):
        """Rank liquid active contracts by 24-hour move and executable spread."""
        try:
            min_quote_volume = float(min_quote_volume)
            max_spread_bps = float(max_spread_bps)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("scan thresholds must be numeric") from exc
        if not math.isfinite(min_quote_volume) or min_quote_volume < 0:
            raise ValueError("min_quote_volume must be finite and nonnegative")
        if not math.isfinite(max_spread_bps) or max_spread_bps <= 0:
            raise ValueError("max_spread_bps must be finite and positive")

        symbols = self.perpetual_symbols()
        if not symbols:
            return []
        tickers = self._call("fetch_tickers", symbols)
        ranked = []
        for symbol in symbols:
            ticker = tickers.get(symbol) or {}
            try:
                bid = _number(ticker.get("bid"), "best bid")
                ask = _number(ticker.get("ask"), "best ask")
                quote_volume = _number(
                    ticker.get("quoteVolume"), "24-hour quote volume",
                    allow_zero=True,
                )
                change_pct = float(ticker.get("percentage"))
                if not math.isfinite(change_pct) or ask < bid:
                    continue
            except (TypeError, ValueError):
                continue
            spread_bps = (ask / bid - 1) * 10_000
            if quote_volume < min_quote_volume or spread_bps > max_spread_bps:
                continue
            ranked.append({
                "symbol": symbol,
                "change_24h_pct": change_pct,
                "quote_volume_24h": quote_volume,
                "spread_bps": spread_bps,
                "bid": bid,
                "ask": ask,
            })
        return sorted(
            ranked,
            key=lambda market: (
                market["quote_volume_24h"],
                abs(market["change_24h_pct"]),
            ),
            reverse=True,
        )

    def snapshot(self, symbol, timeframe="1m", limit=120):
        if timeframe not in TIMEFRAME_MS:
            raise ValueError("unsupported timeframe")
        market = self.client.market(symbol)
        if not (
            market.get("active") is True
            and market.get("swap") is True
            and market.get("linear") is True
            and market.get("settle") == "USDT"
        ):
            raise ValueError("symbol is not an active linear USDT perpetual")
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
            "quote_volume": Decimal(str(ticker.get("quoteVolume") or 0)),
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
