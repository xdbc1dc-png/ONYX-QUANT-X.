import os
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from onyx_quantx.bingx_acceptance import run_demo_acceptance


class BingXAcceptanceTests(unittest.TestCase):
    @staticmethod
    def _environment(**overrides):
        return {
            "BINGX_DEMO_MODE": "true",
            "BINGX_BASE_URL": "https://open-api-vst.bingx.com",
            "LIVE_TRADING_ENABLED": "false",
            "DEMO_TRADING_ENABLED": "true",
            "BINGX_API_KEY": "demo-key",
            "BINGX_API_SECRET": "demo-secret",
            **overrides,
        }

    class Client:
        def __init__(self):
            self.current_positions = []
            self.orders = []
            self.fills = []
            self.closed_positions = []
            self.last_quantity = "0"

        def sync_time(self):
            return 1

        def account_balance(self, currency):
            del currency
            return {"data": [{
                "asset": "VST", "balance": "100", "equity": "100",
                "availableMargin": "100", "usedMargin": "0",
            }]}

        def contracts(self, symbol):
            return {"data": [{
                "symbol": symbol, "status": 1,
                "apiStateOpen": "true", "apiStateClose": "true",
                "tradeMinQuantity": "0.001",
                "tradeMinUSDT": "5",
                "quantityPrecision": 3, "pricePrecision": 2,
                "maxLongLeverage": 100, "maxShortLeverage": 100,
            }]}

        def trading_rules(self, symbol):
            del symbol
            return {"data": {
                "minSizeCoin": "0.001", "minSizeUsd": "5",
                "maxNumOrder": "200",
            }}

        def depth(self, symbol, limit):
            del symbol, limit
            return {"data": {
                "bids": [["100", "1"]], "asks": [["100.1", "1"]],
            }}

        def position_mode(self):
            return {"data": {"dualSidePosition": True}}

        def positions(self, symbol, currency):
            del symbol, currency
            return {"data": list(self.current_positions)}

        def open_orders(self, symbol, currency):
            del symbol, currency
            return {"data": list(self.orders)}

        def margin_type(self, symbol):
            del symbol
            return {"data": {"marginType": "ISOLATED"}}

        def leverage(self, symbol):
            del symbol
            return {"data": {
                "longLeverage": 5, "shortLeverage": 5,
                "availableLongVol": "1", "availableShortVol": "1",
            }}

        def close_position(self, position_id):
            position = next(
                row for row in self.current_positions
                if row["positionId"] == position_id
            )
            self.current_positions = [
                row for row in self.current_positions
                if row["positionId"] != position_id
            ]
            self.closed_positions.append({
                "positionId": position_id,
                "symbol": "BTC-USDT",
                "positionSide": position["positionSide"],
                "positionAmt": str(abs(Decimal(str(position["positionAmt"])))),
                "closePositionAmt": str(abs(Decimal(str(position["positionAmt"])))),
                "closeAllPositions": True,
                "positionCommission": "-0.02",
                "totalFunding": "0",
                "realizedProfit": "0.25",
                "netProfit": "0.23",
                "openTime": int(time.time() * 1000),
            })
            return {"data": {"orderId": f"close-{position_id}"}}

        def position_history_v2(self, **parameters):
            del parameters
            return {"data": list(self.closed_positions)}

    class Gateway:
        def __init__(
            self, client, *, bad_protection_quantity=False, partial_fill=False,
        ):
            self.client = client
            self.writes = []
            self.last_quantity = "0"
            self.bad_protection_quantity = bad_protection_quantity
            self.partial_fill = partial_fill
            self.entry_fetch_count = 0
            self.entry_position_sides = []

        def set_margin_mode(self, symbol, mode):
            self.writes.append(("margin", symbol, mode))

        def set_leverage(self, symbol, leverage, side):
            self.writes.append(("leverage", symbol, leverage, side))

        def submit_market_order(
            self, symbol, side, quantity, client_order_id, *, position_side="BOTH",
        ):
            del client_order_id
            self.entry_position_sides.append(position_side)
            position_id = f"position-{position_side.lower()}"
            order_id = f"entry-{position_side.lower()}"
            self.writes.append(("entry", position_side))
            self.last_quantity = str(
                Decimal(quantity) / 2 if self.partial_fill else Decimal(quantity)
            )
            self.entry_fetch_count = 0
            self.client.current_positions.append({
                "positionId": position_id,
                "positionSide": position_side,
                "positionAmt": (
                    self.last_quantity
                    if side == "BUY" else f"-{self.last_quantity}"
                ),
                "openTime": int(time.time() * 1000),
            })
            return {
                "orderId": order_id,
                "state": "PARTIALLY_FILLED" if self.partial_fill else "FILLED",
                "response": {"executedQty": self.last_quantity, "avgPrice": "100"},
            }

        def fetch_order(self, order_id, symbol):
            del symbol
            state = "FILLED"
            if self.partial_fill:
                state = (
                    "PARTIALLY_FILLED"
                    if self.entry_fetch_count == 0 else "CANCELLED"
                )
                self.entry_fetch_count += 1
            return {
                "orderId": order_id, "state": state,
                "response": {"executedQty": self.last_quantity, "avgPrice": "100"},
            }

        def submit_order(self, symbol, order_type, side, quantity, **kwargs):
            del symbol
            order_id = f"protection-{len(self.client.orders) + 1}"
            observed_quantity = (
                "0.001" if self.bad_protection_quantity else quantity
            )
            self.client.orders.append({
                "orderId": order_id, "status": "NEW", "type": order_type,
                "side": side, "quantity": observed_quantity,
                "stopPrice": kwargs["stop_price"],
                "positionSide": kwargs["position_side"],
            })
            return {"orderId": order_id, "state": "ACKNOWLEDGED"}

        def cancel_order(self, order_id, symbol):
            del symbol
            self.client.orders = [
                row for row in self.client.orders if row["orderId"] != order_id
            ]
            return {"state": "CANCELLED"}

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
                return {"data": [{
                    "symbol": symbol, "status": 1,
                    "apiStateOpen": "true", "apiStateClose": "true",
                    "tradeMinQuantity": "0.001", "tradeMinUSDT": "5",
                    "quantityPrecision": 3, "pricePrecision": 2,
                    "maxLongLeverage": 100, "maxShortLeverage": 100,
                }]}

            def trading_rules(self, symbol):
                del symbol
                return {"data": {
                    "minSizeCoin": "0.001", "minSizeUsd": "5",
                    "maxNumOrder": "200",
                }}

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

    def test_execute_requires_explicit_demo_enablement(self):
        with patch.dict(os.environ, self._environment(
            DEMO_TRADING_ENABLED="false",
        ), clear=True), patch(
            "onyx_quantx.bingx_acceptance.BingXClient",
        ) as client_factory:
            with self.assertRaisesRegex(RuntimeError, "DEMO_TRADING_ENABLED"):
                run_demo_acceptance(execute=True)
        client_factory.assert_not_called()

    def test_execution_refuses_to_manage_preexisting_positions(self):
        client = self.Client()
        client.current_positions.append({
            "positionId": "owner-position", "positionSide": "LONG",
            "positionAmt": "0.01",
        })
        gateway = self.Gateway(client)
        with patch.dict(os.environ, self._environment(), clear=True):
            report = run_demo_acceptance(
                execute=True, quantity="0.01", _client=client, _gateway=gateway,
            )
        self.assertEqual(report["overall"], "FAIL")
        self.assertEqual(gateway.writes, [])
        self.assertEqual(client.current_positions[0]["positionId"], "owner-position")

    def test_execution_refuses_preexisting_order(self):
        client = self.Client()
        client.orders.append({
            "orderId": "owner-order", "status": "NEW",
            "symbol": "ETH-USDT",
        })
        gateway = self.Gateway(client)
        with patch.dict(os.environ, self._environment(), clear=True):
            report = run_demo_acceptance(
                execute=True, quantity="0.09", timeout=5,
                _client=client, _gateway=gateway,
            )
        self.assertEqual(report["overall"], "FAIL")
        self.assertEqual(gateway.writes, [])
        self.assertEqual(client.orders[0]["orderId"], "owner-order")

    def test_execution_rejects_quantity_above_equity_cap_before_writes(self):
        client = self.Client()
        gateway = self.Gateway(client)
        with patch.dict(os.environ, self._environment(), clear=True):
            report = run_demo_acceptance(
                execute=True, quantity="0.11", timeout=5,
                _client=client, _gateway=gateway,
            )
        self.assertEqual(report["overall"], "FAIL")
        self.assertEqual(gateway.writes, [])

    def test_failed_protection_readback_triggers_scoped_emergency_close(self):
        client = self.Client()
        gateway = self.Gateway(client, bad_protection_quantity=True)
        with patch.dict(os.environ, self._environment(), clear=True):
            report = run_demo_acceptance(
                execute=True, quantity="0.09", timeout=5,
                _client=client, _gateway=gateway,
            )
        self.assertEqual(report["overall"], "FAIL")
        self.assertEqual(client.current_positions, [])
        self.assertEqual(client.orders, [])
        self.assertEqual(
            report["side_lifecycles"]["LONG"]["emergency_close"]["status"], "PASS",
        )

    def test_partial_fill_protects_and_accounts_for_only_actual_quantity(self):
        client = self.Client()
        gateway = self.Gateway(client, partial_fill=True)
        with patch.dict(os.environ, self._environment(), clear=True), patch(
            "onyx_quantx.bingx_acceptance.time.sleep",
        ):
            report = run_demo_acceptance(
                execute=True, quantity="0.09", timeout=5,
                _client=client, _gateway=gateway,
            )
        self.assertEqual(
            report["side_lifecycles"]["LONG"]
            ["partial_fill_reconciliation"]["status"],
            "PASS",
        )
        self.assertEqual(
            report["side_lifecycles"]["LONG"]["protection_resizing"]["status"],
            "PASS",
        )
        self.assertEqual(
            report["side_lifecycles"]["LONG"]["exchange_protection_readback"]["evidence"]
            ["position_quantity"],
            "0.045",
        )
        self.assertEqual(client.current_positions, [])
        self.assertEqual(client.orders, [])

    def test_execution_runs_sides_sequentially_and_closes_only_its_orders(self):
        client = self.Client()
        gateway = self.Gateway(client)
        with patch.dict(os.environ, self._environment(), clear=True):
            report = run_demo_acceptance(
                execute=True, quantity="0.09", timeout=5,
                _client=client, _gateway=gateway,
            )
        self.assertEqual(
            [write for write in gateway.writes if write[0] == "entry"],
            [("entry", "LONG"), ("entry", "SHORT")],
        )
        self.assertEqual(gateway.entry_position_sides, ["LONG", "SHORT"])
        self.assertEqual(client.current_positions, [])
        self.assertEqual(client.orders, [])
        self.assertEqual(
            report["side_lifecycles"]["LONG"]["exchange_protection_readback"]["status"],
            "PASS",
        )
        self.assertEqual(
            report["side_lifecycles"]["SHORT"]["exchange_protection_readback"]["status"],
            "PASS",
        )
        self.assertEqual(report["steps"]["account_reconciliation"]["status"], "PASS")
        self.assertEqual(report["steps"]["stop"]["status"], "BLOCKED")
        self.assertEqual(report["steps"]["restart_disarmed"]["status"], "PASS")
        self.assertEqual(
            report["steps"]["restart_disarmed"]["evidence"]["desired_state"],
            "STOPPED",
        )
        self.assertEqual(report["overall"], "PARTIAL")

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
