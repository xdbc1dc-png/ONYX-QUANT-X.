import io
import json
import tempfile
import time
import unittest
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from onyx_quantx.bingx_client import BingXAPIError, BingXCredentialsMissing, BingXError
from onyx_quantx.engine import (
    TIMEFRAMES,
    LiveTradingEngine,
    PaperTradingEngine,
    candle_frame,
)
from onyx_quantx.exchange_state import ExchangeStateStore


class CandleFrameTests(unittest.TestCase):
    def _rows(self, timeframe="5m", count=100, now_ms=1_000_000_000_000):
        duration = TIMEFRAMES[timeframe]
        first = now_ms - (count + 2) * duration
        return [
            [first + index * duration, 100, 102, 99, 101, 10]
            for index in range(count)
        ]

    def test_valid_contiguous_completed_candles_are_retained(self):
        rows = self._rows()
        now_ms = rows[-1][0] + TIMEFRAMES["5m"] * 2
        with patch("onyx_quantx.engine.time.time", return_value=now_ms / 1000):
            frame = candle_frame(rows, "5m")
        self.assertEqual(len(frame), 100)
        self.assertEqual(frame.iloc[-1]["close"], 101)

    def test_forming_candle_is_discarded(self):
        rows = self._rows()
        duration = TIMEFRAMES["5m"]
        now_ms = rows[-1][0] + duration + duration // 2
        rows.append([rows[-1][0] + duration, 101, 103, 100, 102, 12])
        with patch("onyx_quantx.engine.time.time", return_value=now_ms / 1000):
            frame = candle_frame(rows, "5m")
        self.assertEqual(len(frame), 100)

    def test_stale_candles_are_rejected(self):
        rows = self._rows()
        now_ms = rows[-1][0] + TIMEFRAMES["5m"] * 5
        with patch("onyx_quantx.engine.time.time", return_value=now_ms / 1000):
            with self.assertRaisesRegex(ValueError, "Stale"):
                candle_frame(rows, "5m")

    def test_gaps_duplicates_and_unsorted_candles_are_rejected(self):
        rows = self._rows()
        now_ms = rows[-1][0] + TIMEFRAMES["5m"] * 2
        with patch("onyx_quantx.engine.time.time", return_value=now_ms / 1000):
            with self.assertRaisesRegex(ValueError, "Missing or irregular"):
                candle_frame(rows[:40] + rows[41:], "5m")
            with self.assertRaisesRegex(ValueError, "sorted and unique"):
                candle_frame(rows[:50] + [rows[49]] + rows[50:], "5m")
            with self.assertRaisesRegex(ValueError, "sorted and unique"):
                candle_frame(rows[:50] + [rows[51], rows[50]] + rows[52:], "5m")

    def test_invalid_ohlc_is_rejected(self):
        rows = self._rows()
        rows[20][2] = 98
        now_ms = rows[-1][0] + TIMEFRAMES["5m"] * 2
        with patch("onyx_quantx.engine.time.time", return_value=now_ms / 1000):
            with self.assertRaisesRegex(ValueError, "OHLC bounds"):
                candle_frame(rows, "5m")

class EngineHealthTests(unittest.TestCase):
    def test_scan_stops_after_an_entry_or_emergency_halt(self):
        config = SimpleNamespace(mode="DEMO", live_trading_enabled=False)
        signal = SimpleNamespace(side="buy")
        for execution in (
            {"opened": False, "halted": True, "reason": "unverified"},
            {"opened": True, "notional": 5},
            RuntimeError("private failure"),
        ):
            with self.subTest(execution=execution), ExitStack() as stack:
                engine = object.__new__(LiveTradingEngine)
                engine.ready = True
                engine.currency = "VST"
                engine.symbols = ["BTC-USDT", "ETH-USDT"]
                engine.state = Mock()
                engine.state.operating_state.return_value = {
                    "desired_state": "RUNNING", "emergency_halt": 0,
                }
                engine.state.live_snapshot.return_value = {
                    "account": {
                        "sampled_at": time.time(), "equity": "100", "available_margin": "100",
                    },
                    "positions": [],
                }
                engine.reconcile = Mock(return_value={})
                engine.monitor_positions = Mock(return_value={})
                engine._live_frames = Mock(return_value=(
                    {"bid": 1, "ask": 2, "book": {}},
                    {key: None for key in ("1m", "5m", "15m", "1h")},
                ))
                engine._submit_live_signal = (
                    Mock(side_effect=execution) if isinstance(execution, Exception)
                    else Mock(return_value=execution)
                )
                stack.enter_context(patch("onyx_quantx.engine.CFG", config))
                stack.enter_context(patch("onyx_quantx.engine.DEMO_ENTRY_VERIFIED", True))
                stack.enter_context(patch("onyx_quantx.engine.ensemble", return_value=signal))
                for name in (
                    "momentum", "mean_reversion", "breakout", "volatility_expansion",
                    "orderbook_imbalance", "multi_timeframe", "trend_following",
                    "ema_crossover", "rsi_momentum", "macd_momentum",
                    "vwap_reversion", "support_resistance_retest",
                ):
                    stack.enter_context(patch(f"onyx_quantx.engine.{name}"))
                report = engine.run_once()
                engine._submit_live_signal.assert_called_once()
                if isinstance(execution, Exception) or execution.get("halted"):
                    self.assertEqual(report["status"], "HALTED")
                    self.assertNotIn("private failure", str(report))
                if isinstance(execution, Exception):
                    engine.state.set_emergency_halt.assert_called_once()

    def test_missing_demo_credentials_exit_without_service_restart(self):
        from onyx_quantx import __main__ as cli

        config = SimpleNamespace(mode="DEMO", symbols=(), scan_interval=30)
        with patch.object(cli, "CFG", config), \
             patch.object(cli, "LiveTradingEngine", side_effect=BingXCredentialsMissing()), \
             patch("sys.argv", ["onyx_quantx", "--service"]), \
             patch("sys.stderr", new_callable=io.StringIO) as stderr:
            with self.assertRaises(SystemExit) as raised:
                cli.main()
        self.assertEqual(raised.exception.code, 78)
        self.assertEqual(json.loads(stderr.getvalue())["mode"], "DEMO")

    def _startup_engine(self):
        engine = object.__new__(LiveTradingEngine)
        engine.currency = "VST"
        engine.environment = "DEMO_VST"
        engine.client = Mock()
        engine.state = Mock()
        engine.state.operating_state.return_value = {"emergency_halt": 0}
        engine.reconcile = Mock()
        return engine

    def test_demo_startup_retries_only_read_probe_and_then_reconciles(self):
        engine = self._startup_engine()
        engine.client.sync_time.side_effect = [BingXError("transport"), None]
        with patch("onyx_quantx.engine.time.sleep") as sleep, \
             patch("onyx_quantx.engine.CFG", SimpleNamespace(mode="DEMO")), \
             patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(engine._startup(), "ready")
        self.assertEqual(engine.client.sync_time.call_count, 2)
        engine.client.account_balance.assert_called_once_with(currency="VST")
        engine.reconcile.assert_called_once()
        sleep.assert_called_once_with(1)
        self.assertEqual(json.loads(stderr.getvalue())["mode"], "DEMO")

    def test_demo_auth_rejection_reports_details_and_does_not_retry_writes(self):
        engine = self._startup_engine()
        engine.client.account_balance.side_effect = BingXAPIError(
            "failed", status=401, code=100001, exchange_message="Signature invalid",
            path="/openApi/swap/v3/user/balance",
        )
        with patch("onyx_quantx.engine.CFG", SimpleNamespace(mode="DEMO")), \
             patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(engine._startup(), "blocked")
        report = json.loads(stderr.getvalue())
        self.assertEqual(report["status"], "AUTHENTICATION_BLOCKED")
        self.assertEqual(report["phase"], "account_balance")
        self.assertEqual(report["time_sync"], "ok")
        self.assertEqual(report["category"], "authentication_or_permission")
        self.assertEqual(report["http_status"], 401)
        self.assertEqual(report["business_code"], 100001)
        self.assertEqual(report["exchange_message"], "Signature invalid")
        self.assertEqual(engine.client.account_balance.call_count, 1)
        engine.reconcile.assert_not_called()

    def test_startup_retries_are_bounded_and_reconciliation_is_not_replayed(self):
        engine = self._startup_engine()
        engine.client.sync_time.side_effect = BingXError("unavailable")
        with patch("onyx_quantx.engine.time.sleep") as sleep, \
             patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(engine._startup(), "transient")
        self.assertEqual(engine.client.sync_time.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        engine.reconcile.assert_not_called()
        engine.client.sync_time.side_effect = None
        engine.reconcile.side_effect = RuntimeError("unverified protection")
        engine.state.operating_state.return_value = {"emergency_halt": 1}
        with patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(engine._startup(), "blocked")
        engine.reconcile.assert_called_once()
        self.assertEqual(engine.state.record_engine_health.call_args.args[0], "HALTED")

    def test_rate_limit_retry_honors_cooldown(self):
        engine = self._startup_engine()
        engine.client.sync_time.side_effect = [
            BingXAPIError("limited", status=429, code=100410, retry_after=301),
            None,
        ]
        with patch("onyx_quantx.engine.time.sleep") as sleep, \
             patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(engine._startup(), "ready")
        sleep.assert_called_once_with(301)

    def test_failed_startup_exits_without_starting_stream(self):
        engine = self._startup_engine()
        engine._startup = Mock(return_value="transient")
        with patch("onyx_quantx.engine.threading.Thread") as thread:
            self.assertEqual(engine.run_forever(), 75)
        thread.assert_not_called()
        engine._startup.return_value = "blocked"
        self.assertEqual(engine.run_forever(), 78)

    def test_market_data_health_requires_observed_symbol_data(self):
        self.assertEqual(
            PaperTradingEngine._market_data_health({"results": []}),
            "NOT_OBSERVED",
        )
        self.assertEqual(
            PaperTradingEngine._market_data_health({
                "results": [{"status": "UNIVERSE_SCAN_ERROR"}]
            }),
            "UNAVAILABLE",
        )
        self.assertEqual(
            PaperTradingEngine._market_data_health({
                "results": [{"signal": {}}, {"status": "DATA_ERROR"}]
            }),
            "DEGRADED",
        )
        self.assertEqual(
            PaperTradingEngine._market_data_health({
                "results": [{"signal": {}}]
            }),
            "HEALTHY",
        )

    def test_live_filled_quantity_requires_exchange_fill_data(self):
        self.assertEqual(
            str(LiveTradingEngine._filled_quantity({
                "response": {"data": {"executedQty": "0.001"}}
            })),
            "0.001",
        )
        self.assertIsNone(LiveTradingEngine._filled_quantity({
            "response": {"data": {}}
        }))

    def test_authentication_failure_blocks_live_entries(self):
        engine = object.__new__(LiveTradingEngine)
        engine.ready = True
        engine.state = Mock()
        engine.state.operating_state.return_value = {
            "desired_state": "RUNNING", "emergency_halt": 0,
        }
        engine.reconcile = Mock(side_effect=RuntimeError("invalid credential"))
        engine.gateway = Mock()
        result = engine.run_once()
        self.assertEqual(result["status"], "RECONCILIATION_ERROR")
        engine.gateway.submit_market_order.assert_not_called()
        self.assertNotIn("invalid credential", str(result))

    def test_unverified_live_entry_halts_even_after_reconciliation(self):
        engine = object.__new__(LiveTradingEngine)
        engine.ready = True
        engine.state = Mock()
        engine.state.operating_state.return_value = {
            "desired_state": "RUNNING", "emergency_halt": 0,
        }
        engine.reconcile = Mock()
        engine.gateway = Mock()
        result = engine.run_once()
        self.assertEqual(result["status"], "HALTED")
        self.assertFalse(result["live_trading_enabled"])
        engine.state.set_emergency_halt.assert_called_once()
        engine.gateway.submit_market_order.assert_not_called()

    def test_startup_reconciliation_does_not_cancel_pending_stop(self):
        engine = object.__new__(LiveTradingEngine)
        engine.client = Mock()
        engine.client.account_balance.return_value = {"data": [{
            "asset": "USDT", "balance": "100", "equity": "100",
            "availableMargin": "100", "usedMargin": "0",
        }]}
        engine.client.positions.return_value = {"data": []}
        engine.client.open_orders.return_value = {"data": []}
        engine.client.contracts.return_value = {"data": [{"symbol": "BTC-USDT"}]}
        engine.client.position_mode.return_value = {"data": {}}
        engine.client.income.return_value = {"data": []}
        engine.client.ticker.return_value = {"data": {"bid": "10", "ask": "11"}}
        engine.state = Mock()
        engine.state.live_snapshot.return_value = {"positions": []}
        engine.state.operating_state.return_value = {
            "desired_state": "STOPPED", "status": "STOPPING", "emergency_halt": 0,
        }
        engine.reconcile()
        engine.state.set_operating_status.assert_called_once_with("STOPPING")
        engine.state.set_operating_status.reset_mock()
        engine.client.ticker.return_value = {"data": []}
        with self.assertRaisesRegex(RuntimeError, "market data"):
            engine.reconcile()
        engine.state.set_operating_status.assert_not_called()


class LiveStopTests(unittest.TestCase):
    def setUp(self):
        self.engine = object.__new__(LiveTradingEngine)
        self.engine.client = Mock()
        self.engine.state = Mock()
        self.entry = {
            "type": "LIMIT", "positionSide": "LONG", "side": "BUY",
            "symbol": "BTC-USDT", "orderId": "entry",
        }
        self.protection = {
            "type": "STOP_MARKET", "symbol": "BTC-USDT", "orderId": "stop",
            "positionSide": "LONG", "side": "SELL",
        }
        self.position = {"positionId": "position", "positionAmt": "0.01"}

    @patch.dict("os.environ", {"LIVE_STOP_POSITION_POLICY": "FLATTEN"})
    def test_protection_is_retained_and_unresolved_orders_halt(self):
        client = self.engine.client
        client.open_orders.side_effect = [
            {"data": [self.entry, self.protection]},
            {"data": [self.protection]},
            {"data": [self.protection]},
        ]
        client.positions.side_effect = [
            {"data": [self.position]}, {"data": []},
        ]
        self.engine._shutdown_positions()
        client.cancel_all_orders.assert_not_called()
        client.cancel_order.assert_called_once_with("BTC-USDT", order_id="entry")
        client.close_position.assert_called_once_with("position")
        self.engine.state.set_emergency_halt.assert_called_once()

    @patch.dict("os.environ", {"LIVE_STOP_POSITION_POLICY": "FLATTEN"})
    def test_unconfirmed_entry_cancellation_does_not_close_position(self):
        self.engine.client.open_orders.return_value = {"data": [self.entry]}
        self.engine._shutdown_positions()
        self.engine.client.close_position.assert_not_called()
        self.engine.state.set_emergency_halt.assert_called_once()

    @patch.dict("os.environ", {"LIVE_STOP_POSITION_POLICY": "FLATTEN"})
    def test_unknown_order_is_not_cancelled_or_flattened(self):
        self.engine.client.open_orders.return_value = {
            "data": [{**self.entry, "positionSide": "BOTH"}],
        }
        self.engine._shutdown_positions()
        self.engine.client.cancel_order.assert_not_called()
        self.engine.client.close_position.assert_not_called()
        self.engine.state.set_emergency_halt.assert_called_once()

    @patch.dict("os.environ", {"LIVE_STOP_POSITION_POLICY": "FLATTEN"})
    def test_conditional_entry_is_not_mistaken_for_protection(self):
        self.engine.client.open_orders.return_value = {
            "data": [{**self.protection, "side": "BUY"}],
        }
        self.engine._shutdown_positions()
        self.engine.client.cancel_order.assert_not_called()
        self.engine.client.close_position.assert_not_called()
        self.engine.state.set_emergency_halt.assert_called_once()

    @patch.dict("os.environ", {"LIVE_STOP_POSITION_POLICY": "PRESERVE"})
    def test_preserve_cancels_entries_and_reconciles(self):
        self.engine.client.open_orders.side_effect = [
            {"data": [self.entry, self.protection]},
            {"data": [self.protection]},
        ]
        self.engine.reconcile = Mock()
        self.engine._shutdown_positions()
        self.engine.client.cancel_order.assert_called_once_with(
            "BTC-USDT", order_id="entry",
        )
        self.engine.client.close_position.assert_not_called()
        self.engine.reconcile.assert_called_once()
        self.engine.state.set_emergency_halt.assert_not_called()

    @patch.dict("os.environ", {"LIVE_STOP_POSITION_POLICY": "FLATTEN"})
    def test_missing_position_data_does_not_clear_stored_positions(self):
        self.engine.client.open_orders.return_value = {"data": []}
        self.engine.client.positions.return_value = {"data": None}
        self.engine._shutdown_positions()
        self.engine.state.reconcile_positions.assert_not_called()
        self.engine.state.set_emergency_halt.assert_called_once()

    @patch.dict("os.environ", {"LIVE_STOP_POSITION_POLICY": "FLATTEN"})
    def test_missing_positions_after_close_does_not_clear_stored_positions(self):
        self.engine.client.open_orders.return_value = {"data": []}
        self.engine.client.positions.side_effect = [
            {"data": [self.position]}, {"data": None},
        ]
        self.engine._shutdown_positions()
        self.engine.client.close_position.assert_called_once_with("position")
        self.engine.state.reconcile_positions.assert_not_called()
        self.engine.state.set_emergency_halt.assert_called_once()

    @patch.dict("os.environ", {"LIVE_STOP_POSITION_POLICY": "FLATTEN"})
    def test_still_open_position_cannot_report_success(self):
        self.engine.client.open_orders.return_value = {"data": []}
        self.engine.client.positions.return_value = {"data": [self.position]}
        self.engine._shutdown_positions()
        self.engine.client.close_position.assert_called_once_with("position")
        self.engine.state.set_emergency_halt.assert_called_once()

    @patch.dict("os.environ", {"LIVE_STOP_POSITION_POLICY": "FLATTEN"})
    def test_confirmed_flat_account_without_orders_succeeds(self):
        self.engine.client.open_orders.return_value = {"data": []}
        self.engine.client.positions.return_value = {"data": []}
        self.engine._shutdown_positions()
        self.engine.state.reconcile_positions.assert_called_once_with([])
        self.engine.state.reconcile_open_orders.assert_called_once_with([])
        self.engine.state.set_emergency_halt.assert_not_called()


class LiveProtectionReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.position = {
            "symbol": "BTC-USDT",
            "positionSide": "LONG",
            "positionAmt": "0.01",
            "avgPrice": "100",
        }
        self.stop = {
            "symbol": "BTC-USDT",
            "positionSide": "LONG",
            "side": "SELL",
            "type": "STOP_MARKET",
            "status": "NEW",
            "orderId": "stop-1",
            "origQty": "0.01",
            "executedQty": "0",
            "stopPrice": "95",
        }
        self.take_profit = {
            "symbol": "BTC-USDT",
            "positionSide": "LONG",
            "side": "SELL",
            "type": "TAKE_PROFIT_MARKET",
            "status": "NEW",
            "orderId": "take-1",
            "origQty": "0.01",
            "executedQty": "0",
            "stopPrice": "110",
        }

    def test_accepts_exact_active_stop_and_take_profit(self):
        orders = LiveTradingEngine._verified_protection_orders(
            self.position, [self.stop, self.take_profit],
        )
        self.assertEqual(
            {order["protection_type"] for order in orders},
            {"STOP_LOSS", "TAKE_PROFIT"},
        )

    def test_rejects_filled_or_partially_filled_protection(self):
        for status, executed in (("FILLED", "0"), ("PARTIALLY_FILLED", "0.001")):
            with self.subTest(status=status):
                stop = {**self.stop, "status": status, "executedQty": executed}
                self.assertEqual(
                    LiveTradingEngine._verified_protection_orders(
                        self.position, [stop, self.take_profit],
                    ),
                    [],
                )

    def test_rejects_wrong_quantity_side_or_trigger_direction(self):
        variants = (
            {**self.stop, "origQty": "0.009"},
            {**self.stop, "side": "BUY"},
            {**self.stop, "stopPrice": "105"},
            {**self.take_profit, "stopPrice": "90"},
        )
        for bad_order in variants:
            with self.subTest(bad_order=bad_order):
                orders = [
                    bad_order if bad_order["type"] == self.stop["type"]
                    else self.stop,
                    bad_order if bad_order["type"] == self.take_profit["type"]
                    else self.take_profit,
                ]
                self.assertEqual(
                    LiveTradingEngine._verified_protection_orders(
                        self.position, orders,
                    ),
                    [],
                )

    def test_requires_exactly_one_of_each_protection(self):
        self.assertEqual(
            LiveTradingEngine._verified_protection_orders(
                self.position, [self.stop, self.stop, self.take_profit],
            ),
            [],
        )

    def test_one_way_mode_requires_reduce_only_protection(self):
        position = {**self.position, "positionSide": "BOTH", "positionAmt": "-0.01"}
        stop = {
            **self.stop, "positionSide": "BOTH", "side": "BUY",
            "stopPrice": "105",
        }
        take_profit = {
            **self.take_profit, "positionSide": "BOTH", "side": "BUY",
            "stopPrice": "90",
        }
        self.assertEqual(
            LiveTradingEngine._verified_protection_orders(
                position, [stop, take_profit],
            ),
            [],
        )
        protected = [
            {**stop, "reduceOnly": True},
            {**take_profit, "reduceOnly": True},
        ]
        self.assertEqual(
            len(LiveTradingEngine._verified_protection_orders(position, protected)),
            2,
        )


class ProtectionAdjustmentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = ExchangeStateStore(Path(temp.name) / "live.db")
        self.engine = object.__new__(LiveTradingEngine)
        self.engine.state = self.state
        self.engine.gateway = Mock()
        self.position = {
            "symbol": "BTC-USDT",
            "positionSide": "LONG",
            "positionAmt": "0.005",
            "avgPrice": "100",
        }
        self.state.latest_order_intent = Mock(return_value={
            "stop_price": "95",
            "take_profit_price": "110",
        })

    def test_partial_fill_quantity_resizes_both_missing_protections(self):
        mismatched = {
            "symbol": "BTC-USDT",
            "positionSide": "LONG",
            "side": "SELL",
            "type": "STOP_MARKET",
            "orderId": "old-stop",
            "origQty": "0.01",
        }
        self.engine.gateway.cancel_order.return_value = {"state": "CANCELLED"}
        self.engine.gateway.submit_order.side_effect = [
            {"state": "ACKNOWLEDGED", "orderId": "new-stop", "clientOrderId": "c1"},
            {"state": "ACKNOWLEDGED", "orderId": "new-tp", "clientOrderId": "c2"},
        ]
        self.engine.gateway.fetch_order.return_value = {"state": "ACKNOWLEDGED"}

        adjusted = self.engine._adjust_protection_for_position(
            self.position, [mismatched],
        )
        self.assertEqual(len(adjusted), 2)
        self.engine.gateway.cancel_order.assert_called_once_with(
            "old-stop", "BTC-USDT",
        )
        self.assertEqual(self.engine.gateway.submit_order.call_count, 2)
        for call in self.engine.gateway.submit_order.call_args_list:
            self.assertNotIn("reduce_only", call.kwargs)

    def test_one_way_adjustment_uses_reduce_only(self):
        position = {**self.position, "positionSide": "BOTH", "positionAmt": "-0.005"}
        mismatched = {
            "symbol": "BTC-USDT",
            "positionSide": "BOTH",
            "side": "BUY",
            "type": "STOP_MARKET",
            "orderId": "old-stop",
            "origQty": "0.01",
        }
        self.engine.gateway.cancel_order.return_value = {"state": "CANCELLED"}
        self.engine.gateway.submit_order.side_effect = [
            {"state": "ACKNOWLEDGED", "orderId": "new-stop", "clientOrderId": "c1"},
            {"state": "ACKNOWLEDGED", "orderId": "new-tp", "clientOrderId": "c2"},
        ]
        self.engine.gateway.fetch_order.return_value = {"state": "ACKNOWLEDGED"}

        adjusted = self.engine._adjust_protection_for_position(
            position, [mismatched],
        )
        self.assertEqual(len(adjusted), 2)
        for call in self.engine.gateway.submit_order.call_args_list:
            self.assertIs(call.kwargs["reduce_only"], True)

    def test_missing_protection_readback_halts_adjustment(self):
        self.engine.gateway.submit_order.return_value = {
            "state": "ACKNOWLEDGED",
            "orderId": "new-stop",
            "clientOrderId": "c1",
        }
        self.engine.gateway.fetch_order.return_value = {"state": "UNKNOWN"}
        adjusted = self.engine._adjust_protection_for_position(
            self.position, [],
        )
        self.assertFalse(adjusted)


class LiveEntryFinalizationTests(unittest.TestCase):
    def setUp(self):
        self.engine = object.__new__(LiveTradingEngine)
        self.engine.gateway = Mock()
        self.engine.state = Mock()

    def test_filled_order_records_confirmed_fill_without_cancel(self):
        self.engine.gateway.fetch_order.return_value = {
            "state": "FILLED",
            "response": {"executedQty": "0.004"},
        }
        result = self.engine._finalize_entry_order("client-1", "exchange-1", "BTC-USDT")
        self.assertTrue(result["verified"])
        self.assertEqual(result["filled_quantity"], Decimal("0.004"))
        self.engine.gateway.cancel_order.assert_not_called()

    def test_partial_fill_cancels_remainder_and_uses_final_fill_quantity(self):
        self.engine.gateway.fetch_order.side_effect = [
            {"state": "PARTIALLY_FILLED", "response": {"executedQty": "0.002"}},
            {"state": "CANCELLED", "response": {"executedQty": "0.003"}},
        ]
        self.engine.gateway.cancel_order.return_value = {"state": "CANCELLED"}
        result = self.engine._finalize_entry_order("client-1", "exchange-1", "BTC-USDT")
        self.assertTrue(result["verified"])
        self.assertEqual(result["state"], "CANCELLED")
        self.assertEqual(result["filled_quantity"], Decimal("0.003"))
        self.engine.gateway.cancel_order.assert_called_once_with(
            "exchange-1", "BTC-USDT",
        )
        self.engine.state.transition.assert_any_call("client-1", "CANCEL_REQUESTED")

    def test_acknowledged_order_is_cancelled_before_fill_size_is_final(self):
        self.engine.gateway.fetch_order.side_effect = [
            {"state": "ACKNOWLEDGED", "response": {"executedQty": "0"}},
            {"state": "CANCELLED", "response": {"executedQty": "0"}},
        ]
        self.engine.gateway.cancel_order.return_value = {"state": "CANCELLED"}
        result = self.engine._finalize_entry_order("client-1", "exchange-1", "BTC-USDT")
        self.assertTrue(result["verified"])
        self.assertEqual(result["filled_quantity"], Decimal(0))
        self.engine.gateway.cancel_order.assert_called_once()

    def test_ambiguous_cancel_or_reconciliation_fails_closed(self):
        self.engine.gateway.fetch_order.side_effect = [
            {"state": "ACKNOWLEDGED"},
            {"state": "UNKNOWN", "ambiguous": True},
        ]
        self.engine.gateway.cancel_order.return_value = {
            "state": "UNKNOWN", "ambiguous": True,
        }
        result = self.engine._finalize_entry_order("client-1", "exchange-1", "BTC-USDT")
        self.assertFalse(result["verified"])

    def test_missing_exchange_id_fails_closed_without_query(self):
        result = self.engine._finalize_entry_order("client-1", None, "BTC-USDT")
        self.assertFalse(result["verified"])
        self.engine.gateway.fetch_order.assert_not_called()

    def test_malformed_exchange_status_fails_closed(self):
        self.engine.gateway.fetch_order.return_value = None
        self.engine.gateway.cancel_order.return_value = {"state": "UNKNOWN"}
        result = self.engine._finalize_entry_order("client-1", "exchange-1", "BTC-USDT")
        self.assertFalse(result["verified"])

    def test_invalid_or_nonfinite_fill_quantity_is_rejected(self):
        for quantity in ("NaN", "-0.1", "not-a-number"):
            self.assertIsNone(LiveTradingEngine._filled_quantity({
                "response": {"executedQty": quantity},
            }))

class LivePositionMonitorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = ExchangeStateStore(Path(temp.name) / "live.db")
        self.state.save_account_snapshot({
            "asset": "USDT",
            "balance": "100",
            "equity": "103",
            "availableMargin": "90",
            "usedMargin": "13",
            "frozenMargin": "0",
            "unrealizedProfit": "3",
            "realizedProfit": "0",
        })
        self.state.reconcile_positions([{
            "symbol": "BTC-USDT",
            "positionId": "position-1",
            "positionSide": "LONG",
            "positionAmt": "0.01",
            "availableAmt": "0.01",
            "avgPrice": "100",
            "markPrice": "103",
            "liquidationPrice": "80",
            "leverage": 5,
            "initialMargin": "20",
            "unrealizedProfit": "3",
            "realisedProfit": "0",
            "isolated": True,
        }])
        self.state.save_protection_order(
            "stop-1", "STOP_LOSS", "BTC-USDT", "SELL",
            "0.01", "95", status="NEW", verified=True,
        )
        self.state.save_protection_order(
            "take-1", "TAKE_PROFIT", "BTC-USDT", "SELL",
            "0.01", "110", status="NEW", verified=True,
        )
        self.engine = object.__new__(LiveTradingEngine)
        self.engine.state = self.state

    def test_monitor_returns_fresh_account_and_position_metrics(self):
        report = self.engine.monitor_positions()
        self.assertEqual(Decimal(report["equity"]), Decimal(103))
        self.assertEqual(
            Decimal(report["positions"][0]["unrealised_pnl"]),
            Decimal(3),
        )
        self.assertEqual(report["positions"][0]["stop_loss"], "95")
        self.assertEqual(report["positions"][0]["take_profit"], "110")

    def test_monitor_halts_on_missing_or_wrong_quantity_protection(self):
        self.state.save_protection_order(
            "stop-1", "STOP_LOSS", "BTC-USDT", "SELL",
            "0.005", "95", status="NEW", verified=True,
        )
        with self.assertRaisesRegex(RuntimeError, "Live protection mismatch"):
            self.engine.monitor_positions()
        self.assertEqual(
            self.state.operating_state()["emergency_halt"], 1,
        )


class DeterministicLiveSimulatorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = ExchangeStateStore(Path(temp.name) / "live.db")
        self.state.save_account_snapshot({
            "asset": "USDT",
            "balance": "100",
            "equity": "100",
            "availableMargin": "100",
            "usedMargin": "0",
            "frozenMargin": "0",
            "unrealizedProfit": "0",
            "realizedProfit": "0",
        })
        self.state.reconcile_positions([])
        self.state.reconcile_open_orders([])

        self.engine = object.__new__(LiveTradingEngine)
        self.engine.state = self.state
        self.engine.gateway = Mock()
        self.engine.gateway.set_margin_mode.return_value = {"marginType": "CROSSED"}
        self.engine.gateway.set_leverage.return_value = {"longLeverage": 5}
        self.engine.gateway.new_client_order_id.return_value = "onyx-entry-1"
        self.engine.client = Mock()
        self.engine.currency = "USDT"
        self.engine.client.leverage.return_value = {
            "data": {"longLeverage": 5, "shortLeverage": 5},
        }
        self.engine.venue = Mock()
        self.engine.venue.markets.return_value = {
            "BTC/USDT": {
                "precision": {"amount": "0.001", "price": "0.1"},
                "limits": {
                    "amount": {"min": "0.001"},
                    "cost": {"min": "5"},
                },
                "contractSize": 1,
            },
        }
        self.snap = {
            "bid": 100,
            "ask": 100.1,
            "timestamp_ms": time.time() * 1000,
            "quote_volume": Decimal(5000000),
        }
        self.signal = SimpleNamespace(
            side="buy",
            stop_distance=1.0,
            score=0.8,
            reason="deterministic simulator",
        )

    def test_demo_position_cap_blocks_configuration_and_order_writes(self):
        snapshot = {
            "positions": [{"symbol": symbol} for symbol in ("ETH-USDT", "XRP-USDT", "SOL-USDT")],
            "open_orders": [],
        }
        with patch("onyx_quantx.engine.CFG", SimpleNamespace(mode="DEMO")), \
             patch.object(self.state, "live_snapshot", return_value=snapshot):
            result = self.engine._submit_live_signal(
                "BTC-USDT", "BTC/USDT", self.snap, self.signal,
                Decimal(100), Decimal(100), Decimal(0), Decimal(0),
            )
        self.assertIn("maximum open positions", result["reason"])
        self.engine.gateway.set_leverage.assert_not_called()
        self.engine.gateway.submit_market_order.assert_not_called()

    def test_demo_central_risk_gate_uses_three_position_limit(self):
        config = SimpleNamespace(mode="DEMO", live_margin_mode="ISOLATED", live_leverage=5)
        with patch("onyx_quantx.engine.CFG", config), \
             patch("onyx_quantx.engine.validate_futures_order") as gate:
            gate.return_value = {"allowed": False, "reason": "test gate"}
            self.engine._submit_live_signal(
                "BTC-USDT", "BTC/USDT", self.snap, self.signal,
                Decimal(100), Decimal(100), Decimal(0), Decimal(0),
            )
        self.assertEqual(gate.call_args.kwargs["limits"].max_open_positions, 3)

    def test_full_fill_and_protection_are_reconciled_by_simulator(self):
        self.engine.client.positions.return_value = {"data": [{
            "symbol": "BTC-USDT", "positionSide": "LONG",
            "positionAmt": "0.001", "avgPrice": "100",
        }]}
        self.engine.client.open_orders.return_value = {"data": [{
            "symbol": "BTC-USDT", "positionSide": "LONG", "side": "SELL",
            "type": "STOP_MARKET", "status": "NEW", "orderID": "sl-1",
            "origQty": "0.001", "executedQty": "0", "stopPrice": "99",
        }, {
            "symbol": "BTC-USDT", "positionSide": "LONG", "side": "SELL",
            "type": "TAKE_PROFIT_MARKET", "status": "NEW", "orderID": "tp-1",
            "origQty": "0.001", "executedQty": "0", "stopPrice": "102",
        }]}
        self.engine.gateway.submit_market_order.return_value = {
            "state": "ACKNOWLEDGED",
            "orderId": "entry-1",
            "clientOrderId": "onyx-entry-1",
        }
        self.engine.gateway.fetch_order.side_effect = [
            {"state": "FILLED", "response": {"executedQty": "0.001"}},
            {"state": "ACKNOWLEDGED", "response": {"status": "NEW"}},
            {"state": "ACKNOWLEDGED", "response": {"status": "NEW"}},
        ]
        self.engine.gateway.submit_order.side_effect = [
            {"state": "ACKNOWLEDGED", "orderId": "sl-1", "clientOrderId": "onyx-protection-sl-1"},
            {"state": "ACKNOWLEDGED", "orderId": "tp-1", "clientOrderId": "onyx-protection-tp-1"},
        ]

        result = self.engine._submit_live_signal(
            "BTC-USDT", "BTC/USDT", self.snap, self.signal,
            Decimal(100), Decimal(100), Decimal(0), Decimal(0),
        )
        self.assertTrue(result["protected"])
        self.assertEqual(len(self.state.live_snapshot()["orders"]), 1)
        self.state.record_risk_decision(
            "risk-sim", "BTC-USDT", True, "approved",
        )
        self.assertEqual(self.state.live_snapshot()["risk_decisions"][0]["allowed"], 1)

    def test_partial_fill_cancelled_before_protection_submission(self):
        self.engine.client.positions.return_value = {"data": [{
            "symbol": "BTC-USDT", "positionSide": "LONG",
            "positionAmt": "0.0005", "avgPrice": "100",
        }]}
        self.engine.client.open_orders.return_value = {"data": [{
            "symbol": "BTC-USDT", "positionSide": "LONG", "side": "SELL",
            "type": "STOP_MARKET", "status": "NEW", "orderID": "sl-1",
            "origQty": "0.0005", "executedQty": "0", "stopPrice": "99",
        }, {
            "symbol": "BTC-USDT", "positionSide": "LONG", "side": "SELL",
            "type": "TAKE_PROFIT_MARKET", "status": "NEW", "orderID": "tp-1",
            "origQty": "0.0005", "executedQty": "0", "stopPrice": "102",
        }]}
        self.engine.gateway.submit_market_order.return_value = {
            "state": "ACKNOWLEDGED",
            "orderId": "entry-1",
            "clientOrderId": "onyx-entry-1",
        }
        self.engine.gateway.fetch_order.side_effect = [
            {"state": "PARTIALLY_FILLED", "response": {"executedQty": "0.0005"}},
            {"state": "CANCELLED", "response": {"executedQty": "0.0005"}},
            {"state": "ACKNOWLEDGED", "response": {"status": "NEW"}},
            {"state": "ACKNOWLEDGED", "response": {"status": "NEW"}},
        ]
        self.engine.gateway.cancel_order.return_value = {"state": "CANCELLED"}
        self.engine.gateway.submit_order.side_effect = [
            {"state": "ACKNOWLEDGED", "orderId": "sl-1", "clientOrderId": "onyx-protection-sl-1"},
            {"state": "ACKNOWLEDGED", "orderId": "tp-1", "clientOrderId": "onyx-protection-tp-1"},
        ]

        result = self.engine._submit_live_signal(
            "BTC-USDT", "BTC/USDT", self.snap, self.signal,
            Decimal(100), Decimal(100), Decimal(0), Decimal(0),
        )
        self.assertTrue(result["protected"])
        self.assertEqual(result["quantity"], Decimal("0.099"))
        self.assertEqual(
            self.state.live_snapshot()["protections"][0]["quantity"],
            "0.0005",
        )

    def test_stale_market_data_is_rejected_before_submission(self):
        stale = {**self.snap, "timestamp_ms": (time.time() - 120) * 1000}
        result = self.engine._submit_live_signal(
            "BTC-USDT", "BTC/USDT", stale, self.signal,
            Decimal(100), Decimal(100), Decimal(0), Decimal(0),
        )
        self.assertFalse(result["opened"])
        self.assertIn("stale", result["reason"])
        self.engine.gateway.submit_market_order.assert_not_called()

    def test_margin_mode_and_leverage_mismatch_block_submission(self):
        self.engine.client.leverage.return_value = {
            "data": {"longLeverage": 10, "shortLeverage": 10},
        }
        result = self.engine._submit_live_signal(
            "BTC-USDT", "BTC/USDT", self.snap, self.signal,
            Decimal(100), Decimal(100), Decimal(0), Decimal(0),
        )
        self.assertFalse(result["opened"])
        self.assertIn("leverage", result["reason"])
        self.engine.gateway.submit_market_order.assert_not_called()


if __name__ == "__main__":
    unittest.main()
