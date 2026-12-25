import os
import tempfile
import unittest

from onyx_quantx.paper import PaperBroker


class PaperBrokerTests(unittest.TestCase):
    def test_existing_database_is_not_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "paper.db")
            broker = PaperBroker(db_path=path, starting_cash=100)
            broker.open_position(
                symbol="BTC/USDT",
                side="buy",
                price=100,
                stop_distance=1,
            )

            reopened = PaperBroker(db_path=path, starting_cash=999)
            state = reopened.snapshot()

            self.assertEqual(state["initial_cash"], 100)
            self.assertEqual(state["position_count"], 1)
            self.assertEqual(state["mode"], "PAPER")
            self.assertFalse(state["live_orders_enabled"])

    def test_broker_rejects_invalid_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            broker = PaperBroker(
                db_path=os.path.join(directory, "paper.db"),
                starting_cash=100,
            )
            with self.assertRaises(ValueError):
                broker.open_position("BTC/USDT", "hold", 100, 1)


if __name__ == "__main__":
    unittest.main()
