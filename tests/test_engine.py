import unittest
from unittest.mock import Mock, patch

from onyx_quantx.engine import (
    TIMEFRAMES,
    LiveTradingEngine,
    PaperTradingEngine,
    candle_frame,
)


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


if __name__ == "__main__":
    unittest.main()
