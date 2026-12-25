import unittest
from unittest.mock import patch

import ccxt

from onyx_quantx.exchanges import Venue


class ExchangeAdapterTests(unittest.TestCase):
    def _venue(self, ticker_timestamp):
        now_ms = 2_000_000_000_000
        candles = [
            [now_ms - (59 - index) * 60_000, 100, 101, 99, 100, 5]
            for index in range(60)
        ]

        class Client:
            def market(self, symbol):
                return {"limits": {}, "precision": {}}

            def fetch_ticker(self, symbol):
                return {
                    "timestamp": ticker_timestamp,
                    "bid": 100,
                    "ask": 101,
                    "last": 100.5,
                }

            def fetch_order_book(self, symbol, limit):
                return {
                    "timestamp": now_ms,
                    "bids": [[100, 2]],
                    "asks": [[101, 2]],
                }

            def fetch_ohlcv(self, symbol, timeframe, limit):
                return candles

        venue = object.__new__(Venue)
        venue.name = "test"
        venue.client = Client()
        return venue, now_ms

    def test_snapshot_rejects_stale_ticker(self):
        venue, now_ms = self._venue(1_999_000_000_000)
        with patch("onyx_quantx.exchanges.time.time", return_value=now_ms / 1000):
            with self.assertRaisesRegex(ValueError, "stale ticker"):
                venue.snapshot("BTC/USDT")

    def test_snapshot_validates_missing_ticker_timestamp(self):
        venue, now_ms = self._venue(None)
        with patch("onyx_quantx.exchanges.time.time", return_value=now_ms / 1000):
            with self.assertRaisesRegex(ValueError, "ticker timestamp"):
                venue.snapshot("BTC/USDT")

    def test_snapshot_accepts_fresh_valid_public_data(self):
        venue, now_ms = self._venue(2_000_000_000_000)
        with patch("onyx_quantx.exchanges.time.time", return_value=now_ms / 1000):
            snapshot = venue.snapshot("BTC/USDT")
        self.assertEqual(snapshot["symbol"], "BTC/USDT")
        self.assertEqual(snapshot["bid"], 100)
        self.assertEqual(len(snapshot["candles"]), 60)

    def test_retry_recovers_transient_network_error(self):
        venue = object.__new__(Venue)
        calls = []

        class Client:
            def ping(self):
                calls.append(1)
                if len(calls) == 1:
                    raise ccxt.NetworkError("temporary failure")
                return "ok"

        venue.client = Client()
        with patch("onyx_quantx.exchanges.time.sleep"):
            self.assertEqual(venue._call("ping"), "ok")
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
