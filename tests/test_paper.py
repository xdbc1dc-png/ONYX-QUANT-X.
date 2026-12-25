import sqlite3
import tempfile
import unittest
from pathlib import Path

from onyx_quantx.paper import PaperBroker


class PaperBrokerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "paper.db"
        self.broker = PaperBroker(db_path=self.db_path, starting_cash=100)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_profit_compounds_into_larger_next_position(self):
        first = self.broker.open_position("BTC/USDT", "buy", 100, 1)
        self.assertTrue(first["opened"])
        self.broker.close_position("BTC/USDT", 110)
        second = self.broker.open_position("ETH/USDT", "buy", 100, 1)

        self.assertTrue(second["opened"])
        self.assertGreater(second["notional"], first["notional"])
        self.assertGreater(self.broker.snapshot()["equity"], 100)

    def test_account_and_trade_history_survive_restart(self):
        self.broker.open_position("BTC/USDT", "buy", 100, 1)
        self.broker.close_position("BTC/USDT", 110)
        before = self.broker.snapshot()

        restarted = PaperBroker(db_path=self.db_path, starting_cash=5)
        after = restarted.snapshot()

        self.assertEqual(after["initial_cash"], 100)
        self.assertEqual(len(restarted.history()), 1)
        self.assertAlmostEqual(after["equity"], before["equity"])
        self.assertEqual(after["performance"]["trade_count"], 1)
        self.assertEqual(after["performance"]["win_rate"], 100)

    def test_duplicate_open_position_is_rejected(self):
        self.assertTrue(self.broker.open_position("BTC/USDT", "buy", 100, 1)["opened"])
        result = self.broker.open_position("BTC/USDT", "sell", 100, 1)
        self.assertFalse(result["opened"])
        self.assertEqual(result["reason"], "position already open")

    def test_boolean_starting_cash_is_invalid(self):
        with self.assertRaises(ValueError):
            PaperBroker(
                db_path=Path(self.temp_dir.name) / "invalid.db",
                starting_cash=True,
            )

    def test_open_refreshes_stale_daily_risk_state(self):
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "UPDATE account SET day_key='2000-01-01',day_start_equity=1000 "
                "WHERE id=1"
            )

        result = self.broker.open_position("BTC/USDT", "buy", 100, 1)

        self.assertTrue(result["opened"])
        with sqlite3.connect(self.db_path) as db:
            day_start = db.execute(
                "SELECT day_start_equity FROM account WHERE id=1"
            ).fetchone()[0]
        self.assertAlmostEqual(day_start, 100)

    def test_corrupt_account_balance_fails_closed(self):
        with sqlite3.connect(self.db_path) as db:
            db.execute("UPDATE account SET cash=? WHERE id=1", (float("inf"),))
        with self.assertRaisesRegex(ValueError, "stored cash is invalid"):
            self.broker.snapshot()


if __name__ == "__main__":
    unittest.main()
