import time
import unittest
from unittest.mock import patch

import ccxt

from onyx_quantx.exchange_gateway import LiveExchangeGateway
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
                return {
                    "active": True,
                    "swap": True,
                    "linear": True,
                    "settle": "USDT",
                    "limits": {},
                    "precision": {},
                }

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
        venue._markets = None
        venue._markets_loaded_at = None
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

    def test_only_bingx_is_supported(self):
        with self.assertRaisesRegex(ValueError, "only BingX"):
            Venue("coinbase")

    def test_perpetual_universe_requires_active_linear_usdt_swap(self):
        venue = object.__new__(Venue)
        venue._markets = {
            "BTC/USDT:USDT": {
                "active": True, "swap": True, "linear": True, "settle": "USDT",
            },
            "BTC/USDT": {
                "active": True, "spot": True, "swap": False, "settle": None,
            },
            "BTC/USD:BTC": {
                "active": True, "swap": True, "linear": False, "settle": "BTC",
            },
            "OLD/USDT:USDT": {
                "active": False, "swap": True, "linear": True, "settle": "USDT",
            },
            "UNKNOWN/USDT:USDT": {
                "swap": True, "linear": True, "settle": "USDT",
            },
        }
        venue._markets_loaded_at = time.monotonic()
        self.assertEqual(venue.perpetual_symbols(), ["BTC/USDT:USDT"])

    def test_market_scan_filters_illiquid_and_wide_spread_contracts(self):
        venue = object.__new__(Venue)
        venue._markets = {
            "BTC/USDT:USDT": {
                "active": True, "swap": True, "linear": True, "settle": "USDT",
            },
            "ETH/USDT:USDT": {
                "active": True, "swap": True, "linear": True, "settle": "USDT",
            },
            "THIN/USDT:USDT": {
                "active": True, "swap": True, "linear": True, "settle": "USDT",
            },
        }
        venue._markets_loaded_at = time.monotonic()

        class Client:
            def fetch_tickers(self, symbols):
                self.symbols = symbols
                return {
                    "BTC/USDT:USDT": {
                        "bid": 99.99, "ask": 100, "quoteVolume": 10_000_000,
                        "percentage": 4,
                    },
                    "ETH/USDT:USDT": {
                        "bid": 99, "ask": 100, "quoteVolume": 5_000_000,
                        "percentage": -7,
                    },
                    "THIN/USDT:USDT": {
                        "bid": 99.99, "ask": 100, "quoteVolume": 500_000,
                        "percentage": 30,
                    },
                }

        venue.client = Client()
        ranked = venue.scan_perpetuals()
        self.assertEqual(
            [market["symbol"] for market in ranked],
            ["BTC/USDT:USDT"],
        )
        self.assertEqual(
            venue.client.symbols,
            ["BTC/USDT:USDT", "ETH/USDT:USDT", "THIN/USDT:USDT"],
        )

    def test_market_metadata_refreshes_after_cache_ttl(self):
        venue = object.__new__(Venue)
        venue._markets = {"old": {"active": True}}
        venue._markets_loaded_at = 0
        calls = []

        class Client:
            def load_markets(self, **kwargs):
                calls.append(kwargs)
                return {"fresh": {"active": True}}

        venue.client = Client()
        with patch("onyx_quantx.exchanges.time.monotonic", return_value=400):
            self.assertEqual(venue.markets(), {"fresh": {"active": True}})
        self.assertEqual(calls, [{"reload": True}])

    def test_snapshot_rejects_non_perpetual_instrument(self):
        venue, now_ms = self._venue(2_000_000_000_000)
        venue.client.market = lambda symbol: {"active": True, "spot": True}
        with patch("onyx_quantx.exchanges.time.time", return_value=now_ms / 1000):
            with self.assertRaisesRegex(ValueError, "not an active linear USDT perpetual"):
                venue.snapshot("BTC/USDT")


class LiveExchangeGatewayTests(unittest.TestCase):
    def test_live_gateway_is_disabled_by_default(self):
        with self.assertRaisesRegex(RuntimeError, "Live trading is disabled"):
            LiveExchangeGateway(enabled=False)

    def test_network_timeout_returns_unknown_instead_of_retrying_submission(self):
        calls = []

        class Client:
            def create_order(self, *args, **kwargs):
                calls.append(1)
                raise ccxt.RequestTimeout("timeout")

        gateway = LiveExchangeGateway(enabled=True, client=Client())
        with patch("onyx_quantx.exchange_gateway.time.sleep"):
            result = gateway.submit_market_order(
                "BTC/USDT:USDT", "buy", "0.001", "known-client-id"
            )
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertTrue(result["ambiguous"])
        self.assertEqual(result["clientOrderId"], "known-client-id")
        self.assertEqual(len(calls), 1)

    def test_safe_balance_read_retries_transient_network_error(self):
        calls = []

        class Client:
            def fetch_balance(self):
                calls.append(1)
                if len(calls) == 1:
                    raise ccxt.NetworkError("temporary failure")
                return {"USDT": {"free": 50}}

        gateway = LiveExchangeGateway(enabled=True, client=Client())
        with patch("onyx_quantx.exchange_gateway.time.sleep"):
            self.assertEqual(
                gateway.fetch_balance(), {"USDT": {"free": 50}}
            )
        self.assertEqual(len(calls), 2)

    def test_partial_fill_is_classified_by_fill_quantity(self):
        class Client:
            def fetch_order(self, order_id, symbol):
                return {"status": "open", "filled": "0.001"}

        gateway = LiveExchangeGateway(enabled=True, client=Client())
        result = gateway.fetch_order("123", "BTC/USDT:USDT")
        self.assertEqual(result["state"], "PARTIALLY_FILLED")

    def test_demo_gateway_accepts_vst_only_with_explicit_mode(self):
        class Client:
            def fetch_balance(self):
                return {"USDT": {"free": 100}}

        gateway = LiveExchangeGateway(enabled=True, client=Client())
        with patch.dict("os.environ", {
            "BINGX_DEMO_MODE": "true",
            "BINGX_BASE_URL": "https://open-api-vst.bingx.com",
        }):
            self.assertTrue(gateway._raw_bingx is False)


if __name__ == "__main__":
    unittest.main()
