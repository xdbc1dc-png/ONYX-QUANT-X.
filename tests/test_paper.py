import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from onyx_quantx.engine import PaperTradingEngine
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

    def test_operating_state_is_durable_and_blocks_service_entries(self):
        self.assertEqual(self.broker.operating_state()["desired_state"], "STOPPED")
        denied = self.broker.open_position(
            "BTC/USDT", "buy", 100, 1, require_running=True
        )
        self.assertFalse(denied["opened"])
        self.broker.request_operating_state("RUNNING")
        restarted = PaperBroker(db_path=self.db_path)
        self.assertEqual(restarted.operating_state()["desired_state"], "RUNNING")
        opened = restarted.open_position(
            "BTC/USDT", "buy", 100, 1, require_running=True
        )
        self.assertTrue(opened["opened"])

        stopping = restarted.request_operating_state("STOPPED")
        self.assertEqual(stopping["status"], "STOPPING")
        denied = restarted.open_position(
            "ETH/USDT", "buy", 100, 1, require_running=True
        )
        self.assertFalse(denied["opened"])

    def test_engine_health_is_persistent_and_detects_stale_heartbeat(self):
        initial = self.broker.engine_health()
        self.assertEqual(initial["status"], "STOPPED")
        self.assertIsNone(initial["last_heartbeat"])

        self.broker.record_engine_health(
            "RUNNING", "HEALTHY", scan_completed=True
        )
        health = PaperBroker(db_path=self.db_path).engine_health()
        self.assertEqual(health["status"], "RUNNING")
        self.assertEqual(health["market_data"], "HEALTHY")
        self.assertEqual(health["scan_count"], 1)
        self.assertIsNotNone(health["last_scan_at"])

        with patch(
            "onyx_quantx.paper.time.time",
            return_value=health["last_heartbeat"] + 31,
        ):
            stale = self.broker.engine_health(stale_after=30)
        self.assertEqual(stale["status"], "STALE")
        self.assertEqual(stale["reported_status"], "RUNNING")

    def test_engine_health_rejects_unknown_states(self):
        with self.assertRaisesRegex(ValueError, "engine health status"):
            self.broker.record_engine_health("CONNECTED")
        with self.assertRaisesRegex(ValueError, "market data health"):
            self.broker.record_engine_health("RUNNING", "CONNECTED")

    def test_engine_health_table_is_created_for_existing_database(self):
        with sqlite3.connect(self.db_path) as db:
            db.execute("DROP TABLE engine_health")

        migrated = PaperBroker(db_path=self.db_path)

        self.assertEqual(migrated.engine_health()["status"], "STOPPED")

    def test_shutdown_flattens_paper_positions_at_executable_quote(self):
        self.broker.request_operating_state("RUNNING")
        opened = self.broker.open_position("BTC/USDT", "buy", 100, 1)
        self.assertTrue(opened["opened"])
        self.broker.request_operating_state("STOPPED")

        class Venue:
            def markets(self):
                return {}

            def snapshot(self, symbol, timeframe, limit):
                return {"bid": 99, "ask": 101}

        engine = object.__new__(PaperTradingEngine)
        engine.broker = self.broker
        engine.venue = Venue()
        engine._markets_loaded = False
        engine._close_positions_for_shutdown(
            self.broker.snapshot()["open_positions"]
        )

        self.assertEqual(self.broker.snapshot()["open_positions"], [])
        self.assertEqual(self.broker.history()[0]["reason"], "operator_stop")

    def test_engine_restart_requires_new_start(self):
        self.broker.request_operating_state("RUNNING")
        engine = object.__new__(PaperTradingEngine)
        engine.broker = self.broker
        engine._service_mode = False
        calls = []

        def run_once():
            calls.append(self.broker.operating_state()["desired_state"])
            self.broker.request_operating_state("STOPPED")
            return {"mode": "PAPER"}

        sleeps = []

        def stop_loop(_):
            sleeps.append(True)
            if len(sleeps) == 1:
                self.assertEqual(self.broker.operating_state()["desired_state"], "STOPPED")
                self.broker.request_operating_state("RUNNING")
            if len(sleeps) == 2:
                raise StopIteration

        with patch.object(engine, "run_once", side_effect=run_once):
            with patch("onyx_quantx.engine.time.sleep", side_effect=stop_loop):
                with self.assertRaises(StopIteration):
                    engine.run_forever(interval=5)

        self.assertEqual(calls, ["RUNNING"])
        self.assertEqual(self.broker.operating_state()["status"], "STOPPED")
        health = self.broker.engine_health()
        self.assertEqual(health["scan_count"], 1)
        self.assertEqual(health["market_data"], "NOT_OBSERVED")


if __name__ == "__main__":
    unittest.main()
