import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from onyx_quantx.exchange_state import ExchangeStateStore
from vst_demo_lifecycle import run_demo_lifecycle


class VSTDemoLifecycleTests(unittest.TestCase):
    def _env(self, **overrides):
        return {
            "TRADING_MODE": "DEMO",
            "LIVE_TRADING_ENABLED": "false",
            "BINGX_DEMO_MODE": "true",
            "BINGX_BASE_URL": "https://open-api-vst.bingx.com",
            "DEMO_TRADING_ENABLED": "true",
            "BINGX_API_KEY": "key",
            "BINGX_API_SECRET": "secret",
            **overrides,
        }

    def test_production_mode_is_refused_before_client_or_gateway(self):
        with patch.dict(os.environ, self._env(TRADING_MODE="LIVE"), clear=True), \
                patch("vst_demo_lifecycle.run_demo_acceptance") as runner:
            with self.assertRaisesRegex(RuntimeError, "TRADING_MODE=DEMO"):
                run_demo_lifecycle(execute=True, quantity="0.001")
        runner.assert_not_called()

    def test_read_only_mode_never_calls_acceptance_runner(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, self._env(ONYX_DB_PATH=str(Path(directory) / "state.db")), clear=True), \
                patch("vst_demo_lifecycle.run_demo_acceptance") as runner:
            report = run_demo_lifecycle(execute=False, quantity="0.001")
        self.assertEqual(report["overall"], "BLOCKED_READ_ONLY")
        runner.assert_not_called()

    def test_verified_audit_is_reused_idempotently(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "state.db"
            state = ExchangeStateStore(db_path)
            state.record_audit_event(
                "DEMO_VST_LIFECYCLE_VERIFIED", "BTC-USDT", {
                    "verified": True, "environment": "DEMO_VST",
                    "trading_mode": "DEMO", "live_trading_enabled": False,
                    "bingx_demo_mode": True, "entry_fill_verified": True,
                    "stop_loss_verified": True, "take_profit_verified": True,
                    "flat_after_cleanup": True, "reconciled": True,
                },
            )
            with patch.dict(os.environ, self._env(ONYX_DB_PATH=str(db_path)), clear=True), \
                    patch("vst_demo_lifecycle.run_demo_acceptance") as runner:
                report = run_demo_lifecycle(
                    execute=True, quantity="0.001", _state=state,
                )
            self.assertTrue(report["idempotent"])
            self.assertEqual(report["overall"], "PASS")
            runner.assert_not_called()

    def test_incomplete_audit_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            state = ExchangeStateStore(Path(directory) / "state.db")
            state.record_audit_event(
                "DEMO_VST_LIFECYCLE_VERIFIED", "BTC-USDT", {
                    "verified": True, "environment": "DEMO_VST",
                },
            )
            self.assertFalse(state.demo_lifecycle_verified())


if __name__ == "__main__":
    unittest.main()
