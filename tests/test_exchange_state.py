import tempfile
import unittest
from pathlib import Path

from onyx_quantx.exchange_state import ExchangeStateStore


class ExchangeStateStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = ExchangeStateStore(
            Path(temp.name) / "exchange.db"
        )

    def test_duplicate_create_is_idempotent(self):
        first = self.store.create_order(
            "onyx-1", "BTC/USDT:USDT", "buy", "market", "0.001"
        )
        duplicate = self.store.create_order(
            "onyx-1", "BTC/USDT:USDT", "sell", "limit", "1", "100"
        )
        self.assertEqual(first["state"], "CREATED")
        self.assertEqual(first["client_order_id"], "onyx-1")
        self.assertEqual(dict(duplicate), dict(first))

    def test_order_state_transition_is_persisted(self):
        self.store.create_order(
            "onyx-2", "ETH/USDT:USDT", "sell", "limit", "0.1", "3000"
        )
        submitted = self.store.transition(
            "onyx-2", "SUBMITTED", "exchange-2", {"accepted": True}
        )
        unknown = self.store.transition(
            "onyx-2", "UNKNOWN", "exchange-2", {"timeout": True}
        )
        self.assertEqual(submitted["state"], "SUBMITTED")
        self.assertEqual(unknown["state"], "UNKNOWN")
        self.assertEqual(len(self.store.list_orders()), 1)

    def test_invalid_state_is_rejected(self):
        self.store.create_order(
            "onyx-3", "SOL/USDT:USDT", "buy", "market", "1"
        )
        with self.assertRaisesRegex(ValueError, "invalid exchange order state"):
            self.store.transition("onyx-3", "COMPLETED")


if __name__ == "__main__":
    unittest.main()
