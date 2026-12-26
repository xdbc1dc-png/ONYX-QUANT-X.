import json
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from onyx_quantx import dashboard
from onyx_quantx.dashboard import DashboardHandler, validate_binding
from onyx_quantx.paper import PaperBroker


class DashboardSecurityTests(unittest.TestCase):
    def test_exchange_raw_response_is_not_returned_to_dashboard(self):
        self.assertEqual(
            dashboard._public_row({
                "symbol": "BTC-USDT",
                "raw_response": "private",
                "raw_intent": "private",
                "details": "private",
            }),
            {"symbol": "BTC-USDT"},
        )

    def test_loopback_binding_needs_no_remote_token(self):
        validate_binding("127.0.0.1", None)
        validate_binding("localhost", None)

    def test_remote_binding_requires_long_token(self):
        with self.assertRaises(RuntimeError):
            validate_binding("0.0.0.0", None)
        with self.assertRaises(RuntimeError):
            validate_binding("0.0.0.0", "too-short")
        validate_binding("0.0.0.0", "a" * 32)

    def test_remote_requests_require_bearer_token(self):
        handler = object.__new__(DashboardHandler)
        handler.server = SimpleNamespace(
            server_address=("0.0.0.0", 8765),
            dashboard_token="s" * 40,
        )
        handler.headers = {"Authorization": "Bearer " + "s" * 40}
        self.assertTrue(handler._authorized())
        handler.headers = {"Authorization": "Bearer wrong"}
        self.assertFalse(handler._authorized())
        handler.headers = {}
        self.assertFalse(handler._authorized())

    def test_start_stop_controls_persist_state_and_reject_cross_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            broker = PaperBroker(db_path=f"{tmp}/paper.db")
            paper_cfg = SimpleNamespace(
                mode="PAPER",
                db_path=f"{tmp}/paper.db",
                starting_cash_usd=100,
                live_trading_enabled=False,
            )
            with patch.object(dashboard, "broker", broker), patch.object(
                dashboard, "CFG", paper_cfg
            ):
                server = dashboard.create_server("127.0.0.1", 0)
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                base = f"http://127.0.0.1:{server.server_address[1]}"
                try:
                    with urlopen(base + "/api/state") as response:
                        state = json.loads(response.read())
                    self.assertEqual(
                        state["health"]["status"], "STOPPED"
                    )
                    self.assertEqual(
                        state["health"]["market_data"], "NOT_OBSERVED"
                    )
                    self.assertEqual(
                        state["health"]["exchange"], "public_market_data_only"
                    )

                    for action, expected in (
                        ("start", "RUNNING"),
                        ("stop", "STOPPED"),
                    ):
                        request = Request(
                            base + "/api/control",
                            data=json.dumps({"action": action}).encode(),
                            headers={
                                "Content-Type": "application/json",
                                "Origin": base,
                            },
                            method="POST",
                        )
                        with urlopen(request) as response:
                            payload = json.loads(response.read())
                            self.assertEqual(response.status, 202)
                        self.assertEqual(
                            payload["operating_state"]["desired_state"],
                            expected,
                        )

                    request = Request(
                        base + "/api/control",
                        data=b'{"action":"start"}',
                        headers={
                            "Content-Type": "application/json",
                            "Origin": "https://attacker.example",
                        },
                        method="POST",
                    )
                    with self.assertRaises(HTTPError) as error:
                        urlopen(request)
                    self.assertEqual(error.exception.code, 403)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
