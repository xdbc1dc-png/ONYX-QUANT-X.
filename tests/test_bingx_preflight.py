import contextlib
import io
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from onyx_quantx.bingx_client import PRODUCTION_BASE_URL, VST_BASE_URL, BingXClient
from onyx_quantx.bingx_preflight import check_demo, main


class DemoClient:
    base_url = VST_BASE_URL

    def sync_time(self):
        return 1000

    def contracts(self, symbol):
        return {"data": [{"symbol": symbol}]}

    def depth(self, symbol, limit):
        return {"data": {"bids": [["10", "1"]], "asks": [["11", "1"]]}}

    def account_balance(self, currency):
        assert currency == "VST"
        return {"data": [{
            "asset": "VST", "balance": "100", "equity": "100",
            "availableMargin": "100", "usedMargin": "0",
        }]}

    def positions(self, currency):
        assert currency == "VST"
        return {"data": []}


class BingXDemoPreflightTests(unittest.TestCase):
    def test_systemd_separates_engine_credentials_from_dashboard(self):
        units = Path(__file__).resolve().parent.parent / "deploy/systemd"
        engine = (units / "onyx-quantx-engine.service").read_text()
        demo_engine = (units / "onyx-quantx-engine-demo.service").read_text()
        dashboard = (units / "onyx-quantx-dashboard.service").read_text()
        self.assertIn("EnvironmentFile=-/etc/onyx-quantx/credentials.env", engine)
        self.assertIn(
            "EnvironmentFile=-/etc/onyx-quantx/credentials.env", demo_engine
        )
        service_units = [path.read_text() for path in units.glob("*.service")]
        credential_consumers = [
            unit for unit in service_units if "credentials.env" in unit
        ]
        # Only the two engine units may consume credentials; the dashboard
        # must never see them.
        self.assertEqual(sorted(credential_consumers), sorted([engine, demo_engine]))
        self.assertIn("TRADING_MODE=DEMO", demo_engine)
        self.assertIn("LIVE_TRADING_ENABLED=false", demo_engine)
        self.assertIn("BINGX_BASE_URL=https://open-api-vst.bingx.com", demo_engine)
        self.assertNotIn("credentials.env", dashboard)
        self.assertIn("EnvironmentFile=-/etc/onyx-quantx/dashboard.env", dashboard)
        self.assertFalse((units / "onyx-quantx-demo-check.service").exists())
        self.assertIn("UnsetEnvironment=BINGX_API_KEY BINGX_API_SECRET", dashboard)

    def test_read_only_demo_check_reports_permission_limit(self):
        result = check_demo(DemoClient())
        self.assertEqual(result["authentication"], "OK")
        self.assertEqual(result["futures_trading_permission"], "NOT_VERIFIED")

    def test_production_is_rejected_before_any_request(self):
        client = DemoClient()
        client.base_url = PRODUCTION_BASE_URL
        with self.assertRaisesRegex(ValueError, "VST"):
            check_demo(client)

    def test_missing_and_invalid_credentials_fail_without_exposing_errors(self):
        with patch.dict(os.environ, {"BINGX_API_KEY": "", "BINGX_API_SECRET": ""}):
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                self.assertEqual(main(), 1)
            self.assertNotIn("BINGX_API_KEY", output.getvalue())

        with patch("onyx_quantx.bingx_preflight.BingXClient",
                   side_effect=RuntimeError("placeholder-private-value")):
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                self.assertEqual(main(), 1)
            self.assertNotIn("placeholder-private-value", output.getvalue())

    def test_explicit_demo_endpoint_and_credentials_from_environment(self):
        with patch.dict(os.environ, {
            "BINGX_DEMO_MODE": "true",
            "BINGX_BASE_URL": VST_BASE_URL,
            "BINGX_API_KEY": "k",
            "BINGX_API_SECRET": "s",
        }):
            client = BingXClient()
            self.assertEqual(client.base_url, VST_BASE_URL)
            self.assertEqual(client.api_key, "k")
            self.assertEqual(client.api_secret, "s")

    def test_unknown_demo_flag_does_not_select_production(self):
        with patch.dict(os.environ, {"BINGX_DEMO_MODE": "typo"}):
            with self.assertRaisesRegex(ValueError, "true or false"):
                BingXClient("example-key", "example-secret")

    def test_invalid_futures_read_fails(self):
        client = DemoClient()
        client.positions = lambda currency: {"data": None}
        with self.assertRaisesRegex(ValueError, "position"):
            check_demo(client)
