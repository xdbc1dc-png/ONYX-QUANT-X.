import tempfile
import unittest
from pathlib import Path

from onyx_quantx.exchange_state import ExchangeStateStore


class ExchangeStateStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = ExchangeStateStore(
            Path(temp.name) / "exchange.db"
        )

    def test_duplicate_create_is_idempotent(self):
        first = self.store.create_order(
            "onyx-1", "BTC/USDT:USDT", "buy", "market", "0.001"
        )
        duplicate = self.store.create_order(
            "onyx-1", "BTC/USDT:USDT", "sell", "limit", "1", "100"
        )
        self.assertEqual(first["state"], "CREATED")
        self.assertEqual(first["client_order_id"], "onyx-1")
        self.assertEqual(dict(duplicate), dict(first))

    def test_engine_restart_disarms_running_state_without_clearing_halt(self):
        self.store.record_engine_health(
            "READY", exchange="PRODUCTION", market_data="HEALTHY",
            reconciled=True,
        )
        self.store.request_operating_state("RUNNING")
        self.store.stop_on_engine_start()
        state = self.store.operating_state()
        self.assertEqual(state["desired_state"], "STOPPED")
        self.assertEqual(state["status"], "STOPPING")
        self.store.set_emergency_halt(True, "test halt")
        self.store.stop_on_engine_start()
        state = self.store.operating_state()
        self.assertEqual(state["status"], "HALTED")
        self.assertEqual(state["emergency_halt"], 1)

    def test_live_start_requires_fresh_ready_reconciliation(self):
        with self.assertRaisesRegex(RuntimeError, "readiness is not verified"):
            self.store.request_operating_state("RUNNING")
        self.store.record_engine_health(
            "READY",
            exchange="DEMO_VST",
            market_data="HEALTHY",
            reconciled=True,
        )
        state = self.store.request_operating_state("RUNNING")
        self.assertEqual(state["desired_state"], "RUNNING")

    def test_live_start_rejects_stale_ready_reconciliation(self):
        self.store.record_engine_health(
            "READY",
            exchange="PRODUCTION",
            market_data="HEALTHY",
            reconciled=True,
        )
        with self.store._db() as db:
            db.execute(
                "UPDATE live_engine_health SET last_reconciliation=?,heartbeat=? "
                "WHERE singleton=1",
                (0, 0),
            )
        with self.assertRaisesRegex(RuntimeError, "stale"):
            self.store.request_operating_state("RUNNING")

    def test_live_start_accepts_fresh_stopped_health(self):
        self.store.record_engine_health(
            "STOPPED",
            exchange="DEMO_VST",
            market_data="HEALTHY",
            reconciled=True,
        )
        state = self.store.request_operating_state("RUNNING")
        self.assertEqual(state["desired_state"], "RUNNING")

    def test_order_state_transition_is_persisted(self):
        self.store.create_order(
            "onyx-2", "ETH/USDT:USDT", "sell", "limit", "0.1", "3000"
        )
        submitted = self.store.transition(
            "onyx-2", "SUBMITTED", "exchange-2", {"accepted": True}
        )
        unknown = self.store.transition(
            "onyx-2", "UNKNOWN", "exchange-2", {"timeout": True}
        )
        self.assertEqual(submitted["state"], "SUBMITTED")
        self.assertEqual(unknown["state"], "UNKNOWN")
        self.assertEqual(len(self.store.list_orders()), 1)

    def test_protection_orders_are_persisted_and_visible(self):
        self.store.save_protection_order(
            "sl-1",
            "STOP_LOSS",
            "BTC-USDT",
            "SELL",
            "0.001",
            "95000",
            status="NEW",
            verified=True,
            raw_response={"accepted": True},
        )
        self.store.save_protection_order(
            "tp-1",
            "TAKE_PROFIT",
            "BTC-USDT",
            "SELL",
            "0.001",
            "105000",
            status="NEW",
            verified=True,
            raw_response={"accepted": True},
        )
        snapshot = self.store.live_snapshot()
        self.assertEqual(len(snapshot["protections"]), 2)
        self.assertEqual(
            {item["protection_type"] for item in snapshot["protections"]},
            {"STOP_LOSS", "TAKE_PROFIT"},
        )

    def test_exchange_reconciliation_invalidates_previously_verified_protection(self):
        self.store.save_protection_order(
            "sl-1", "STOP_LOSS", "BTC-USDT", "SELL", "0.001", "95000",
            status="NEW", verified=True,
        )
        self.store.invalidate_protection_orders()
        protection = self.store.live_snapshot()["protections"][0]
        self.assertEqual(protection["status"], "UNKNOWN")
        self.assertEqual(protection["verified"], 0)

    def test_performance_snapshot_persists_equity_fees_funding_and_pnl(self):
        self.store.save_account_snapshot({
            "asset": "USDT",
            "balance": "100",
            "equity": "103",
            "availableMargin": "90",
            "usedMargin": "13",
            "frozenMargin": "0",
            "unrealizedProfit": "3",
            "realizedProfit": "0",
        })
        self.store.record_performance_snapshot(
            equity="103",
            available_margin="90",
            realised_pnl="0",
            unrealised_pnl="3",
            fees="0.1",
            funding="-0.05",
            gross_exposure="20",
        )
        performance = self.store.live_snapshot()["performance"]
        self.assertEqual(len(performance), 1)
        self.assertEqual(performance[0]["equity"], "103")
        self.assertEqual(performance[0]["fees"], "0.1")
        self.assertEqual(performance[0]["funding"], "-0.05")

    def test_fill_history_is_persisted_deduplicated_and_decimal_text(self):
        fill = {
            "tradeId": "fill-1",
            "orderId": "order-1",
            "clientOrderId": "onyx-1",
            "symbol": "BTC-USDT",
            "side": "BUY",
            "quantity": "0.001",
            "price": "100.25",
            "commission": "0.0001",
            "commissionAsset": "USDT",
            "realizedPnl": "0",
            "time": 1_700_000_000_000,
        }
        inserted = self.store.record_fill_history([fill])
        duplicate = self.store.record_fill_history([fill])
        snapshot = self.store.live_snapshot()
        self.assertEqual(inserted, 1)
        self.assertEqual(duplicate, 0)
        self.assertEqual(len(snapshot["executions"]), 1)
        self.assertEqual(snapshot["executions"][0]["symbol"], "BTC-USDT")

    def test_invalid_state_is_rejected(self):
        self.store.create_order(
            "onyx-3", "SOL/USDT:USDT", "buy", "market", "1"
        )
        with self.assertRaisesRegex(ValueError, "invalid exchange order state"):
            self.store.transition("onyx-3", "COMPLETED")

    def test_live_account_snapshot_and_positions_are_exchange_reconciled(self):
        account = {
            "asset": "USDT",
            "balance": "100.0",
            "equity": "103.0",
            "availableMargin": "90.0",
            "usedMargin": "10.0",
            "frozenMargin": "0.0",
            "unrealizedProfit": "3.0",
            "realizedProfit": "0.0",
            "shortUid": "12345",
        }
        snapshot = self.store.save_account_snapshot(account)
        self.assertEqual(snapshot["equity"], 103.0)
        self.assertEqual(snapshot["short_uid"], "12345")

        position = {
            "symbol": "BTC-USDT",
            "positionId": "position-1",
            "positionSide": "LONG",
            "positionAmt": "0.01",
            "availableAmt": "0.01",
            "avgPrice": "100000",
            "markPrice": "100300",
            "liquidationPrice": "80000",
            "leverage": 5,
            "initialMargin": "200",
            "unrealizedProfit": "3",
            "realisedProfit": "0",
            "isolated": True,
        }
        rows = self.store.reconcile_positions([position])
        self.assertEqual(rows[0]["position_id"], "position-1")
        self.assertEqual(rows[0]["position_side"], "LONG")
        self.assertEqual(rows[0]["mark_price"], 100300.0)
        self.assertEqual(self.store.reconcile_positions([]), [])
        self.assertEqual(self.store.live_snapshot()["positions"], [])

    def test_income_categories_are_separate_and_deduplicated(self):
        entries = [
            {
                "tranId": "fund-1",
                "incomeType": "FUNDING_FEE",
                "income": "-0.2",
                "asset": "USDT",
                "time": 1_700_000_000_000,
                "symbol": "BTC-USDT",
            },
            {
                "tranId": "fee-1",
                "incomeType": "TRADING_FEE",
                "income": "-0.1",
                "asset": "USDT",
                "time": 1_700_000_000_001,
            },
            {
                "tranId": "pnl-1",
                "incomeType": "REALIZED_PNL",
                "income": "1.5",
                "asset": "USDT",
                "time": 1_700_000_000_002,
            },
        ]
        self.assertEqual(self.store.record_income(entries), 3)
        self.assertEqual(self.store.record_income(entries), 0)
        with self.store._db() as db:
            categories = db.execute(
                "SELECT category FROM live_income_ledger ORDER BY category"
            ).fetchall()
        self.assertEqual(
            [row["category"] for row in categories],
            ["FUNDING_FEE", "REALIZED_PNL", "TRADING_FEE"],
        )

    def test_running_state_persists_and_emergency_halt_blocks_restart(self):
        self.assertEqual(
            self.store.operating_state()["desired_state"], "STOPPED"
        )
        self.store.record_engine_health(
            "READY", exchange="PRODUCTION", market_data="HEALTHY",
            reconciled=True,
        )
        self.store.request_operating_state("RUNNING")
        self.assertEqual(
            self.store.operating_state()["desired_state"], "RUNNING"
        )
        self.store.set_emergency_halt(True, "failed protection verification")
        with self.assertRaisesRegex(RuntimeError, "emergency halt"):
            self.store.request_operating_state("RUNNING")
        self.assertEqual(
            self.store.operating_state()["status"], "HALTED"
        )
        self.store.set_emergency_halt(False)
        self.assertEqual(
            self.store.operating_state()["desired_state"], "STOPPED"
        )

    def test_websocket_fills_are_deduplicated_and_persisted(self):
        event = {
            "e": "TRADE_UPDATE",
            "E": 1_700_000_000_000,
            "o": {
                "s": "BTC-USDT",
                "c": "onyx-fill-1",
                "S": "BUY",
                "o": "MARKET",
                "q": "0.01",
                "p": "0",
                "i": "9007199254740999",
                "x": "TRADE",
                "X": "PARTIALLY_FILLED",
                "td": "trade-1",
                "l": "0.005",
                "L": "100000",
                "n": "0.05",
                "N": "USDT",
                "rp": "0",
                "T": 1_700_000_000_000,
            },
        }
        self.assertTrue(self.store.record_websocket_event(event))
        self.assertFalse(self.store.record_websocket_event(event))
        orders = self.store.list_orders()
        self.assertEqual(orders[0]["state"], "PARTIALLY_FILLED")
        self.assertEqual(orders[0]["exchange_order_id"], "9007199254740999")
        with self.store._db() as db:
            execution = db.execute(
                "SELECT * FROM live_execution_ledger"
            ).fetchone()
        self.assertEqual(execution["execution_id"], "trade-1")
        self.assertEqual(execution["quantity"], 0.005)
        self.assertEqual(execution["commission"], 0.05)


if __name__ == "__main__":
    unittest.main()
