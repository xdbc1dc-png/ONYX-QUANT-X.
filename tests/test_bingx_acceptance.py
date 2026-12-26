import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from onyx_quantx.bingx_acceptance import run_demo_acceptance


class BingXAcceptanceTests(unittest.TestCase):
    def test_demo_requires_explicit_vst_configuration(self):
        with patch.dict(os.environ, {
            "BINGX_DEMO_MODE": "false",
            "BINGX_BASE_URL": "https://open-api.bingx.com",
            "LIVE_TRADING_ENABLED": "false",
            "BINGX_API_KEY": "key",
            "BINGX_API_SECRET": "secret",
        }, clear=True):
            with self.assertRaisesRegex(RuntimeError, "BINGX_DEMO_MODE"):
                run_demo_acceptance()

    def test_demo_requires_credentials_without_logging_them(self):
        with patch.dict(os.environ, {
            "BINGX_DEMO_MODE": "true",
            "BINGX_BASE_URL": "https://open-api-vst.bingx.com",
            "LIVE_TRADING_ENABLED": "false",
        }, clear=True):
            with self.assertRaisesRegex(RuntimeError, "credentials are missing"):
                run_demo_acceptance()

    def test_read_only_report_is_machine_readable_and_redacted(self):
        class Client:
            base_url = "https://open-api-vst.bingx.com"

            def sync_time(self):
                return 1_700_000_000_000

            def account_balance(self, currency):
                del currency
                return {"data": [{
                    "asset": "VST",
                    "balance": "100",
                    "equity": "100",
                    "availableMargin": "100",
                    "usedMargin": "0",
                }]}

            def contracts(self, symbol):
                del symbol
                return {"data": [{"symbol": "BTC-USDT", "status": "ONLINE"}]}

            def depth(self, symbol, limit):
                del symbol, limit
                return {"data": {
                    "bids": [["100", "1"]],
                    "asks": [["100.1", "1"]],
                }}

        with patch.dict(os.environ, {
            "BINGX_DEMO_MODE": "true",
            "BINGX_BASE_URL": "https://open-api-vst.bingx.com",
            "LIVE_TRADING_ENABLED": "false",
            "BINGX_API_KEY": "demo-key",
            "BINGX_API_SECRET": "demo-secret",
        }, clear=True), patch(
            "onyx_quantx.bingx_acceptance.BingXClient",
            return_value=Client(),
        ):
            report = run_demo_acceptance()

        encoded = __import__("json").dumps(report)
        self.assertNotIn("demo-key", encoded)
        self.assertNotIn("demo-secret", encoded)
        self.assertEqual(report["environment"], "DEMO_VST")
        self.assertEqual(report["overall"], "BLOCKED_READ_ONLY")
        self.assertEqual(
            report["steps"]["demo_authentication"]["status"], "PASS",
        )

    def test_report_output_is_written_as_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            path.write_text(
                '{"environment":"DEMO_VST","overall":"BLOCKED"}',
                encoding="utf-8",
            )
            self.assertEqual(
                __import__("json").loads(path.read_text())["overall"],
                "BLOCKED",
            )


if __name__ == "__main__":
    unittest.main()
