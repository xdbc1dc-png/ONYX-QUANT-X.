import unittest
from decimal import Decimal

from onyx_quantx.risk import (
    FuturesRiskLimits,
    RiskLimits,
    size_futures_order,
    size_position,
    validate_futures_order,
)


class AllocatorTests(unittest.TestCase):

    def test_central_gate_rejects_when_equity_or_portfolio_changed(self):
        approved = validate_futures_order(
            equity=160,
            available_margin=150,
            reserved_margin=10,
            proposed_notional=16,
            leverage=5,
            spread_bps=8,
            liquidity_usd=5_000_000,
            data_age_seconds=2,
            exchange_connected=True,
            open_position_count=1,
            current_exposure=20,
            correlated_exposure=0,
            day_start_equity=160,
            peak_equity=160,
        )
        self.assertTrue(approved["allowed"])

        exhausted = validate_futures_order(
            equity=80,
            available_margin=20,
            reserved_margin=20,
            proposed_notional=8,
            leverage=5,
            spread_bps=8,
            liquidity_usd=5_000_000,
            data_age_seconds=2,
            exchange_connected=True,
            open_position_count=1,
            current_exposure=24,
            correlated_exposure=0,
            day_start_equity=100,
            peak_equity=160,
        )
        self.assertFalse(exhausted["allowed"])

    def test_futures_risk_requires_connected_data_and_margin(self):
        limits = FuturesRiskLimits()
        approved = validate_futures_order(
            equity=160,
            available_margin=100,
            reserved_margin=0,
            proposed_notional=16,
            leverage=5,
            spread_bps=10,
            liquidity_usd=5_000_000,
            data_age_seconds=2,
            exchange_connected=True,
            open_position_count=1,
            current_exposure=10,
            correlated_exposure=0,
            day_start_equity=160,
            peak_equity=160,
            limits=limits,
        )
        self.assertTrue(approved["allowed"])
        self.assertEqual(approved["required_margin"], Decimal("3.2"))

    def test_futures_risk_rejects_stale_disconnected_and_exhausted_margin(self):
        base = {
            "equity": 100,
            "available_margin": 100,
            "reserved_margin": 95,
            "proposed_notional": 50,
            "leverage": 5,
            "spread_bps": 10,
            "liquidity_usd": 5_000_000,
            "data_age_seconds": 2,
            "exchange_connected": True,
            "open_position_count": 1,
            "current_exposure": 0,
            "correlated_exposure": 0,
            "day_start_equity": 100,
            "peak_equity": 100,
        }
        disconnected = dict(base)
        disconnected["exchange_connected"] = False
        self.assertFalse(validate_futures_order(
            **disconnected
        )["allowed"])
        stale = dict(base)
        stale["data_age_seconds"] = 31
        self.assertFalse(validate_futures_order(
            **stale
        )["allowed"])
        exhausted = dict(base)
        exhausted["proposed_notional"] = 20
        exhausted["leverage"] = 20
        self.assertFalse(validate_futures_order(
            **exhausted
        )["allowed"])

    def test_position_scales_with_equity(self):
        limits = RiskLimits()

        first = size_position(
            equity=100,
            price=100,
            stop_distance=1,
            limits=limits,
            available_cash=100,
        )

        second = size_position(
            equity=160,
            price=100,
            stop_distance=1,
            limits=limits,
            available_cash=160,
        )

        self.assertTrue(first["allowed"])
        self.assertTrue(second["allowed"])
        self.assertAlmostEqual(first["notional"], 10.0 / (1 + limits.slippage_rate))
        self.assertAlmostEqual(second["notional"], 16.0 / (1 + limits.slippage_rate))

    def test_cash_availability_limits_position(self):
        result = size_position(
            equity=100,
            price=100,
            stop_distance=1,
            limits=RiskLimits(),
            available_cash=10,
        )

        self.assertTrue(result["allowed"])
        self.assertLessEqual(result["notional"], 10)

    def test_existing_exposure_reduces_new_position(self):
        result = size_position(
            equity=100,
            price=100,
            stop_distance=1,
            limits=RiskLimits(),
            current_exposure=24,
            available_cash=100,
        )

        self.assertTrue(result["allowed"])
        self.assertLessEqual(result["notional"] * (1 + RiskLimits().slippage_rate), 6.0)

    def test_no_position_when_daily_loss_limit_reached(self):
        result = size_position(
            equity=97,
            price=100,
            stop_distance=1,
            limits=RiskLimits(),
            day_start_equity=100,
            available_cash=97,
        )

        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "daily loss limit reached")

    def test_invalid_risk_inputs_fail_closed(self):
        with self.assertRaises(ValueError):
            size_position(
                equity=100,
                price=100,
                stop_distance=1,
                current_exposure=True,
            )
        with self.assertRaises(ValueError):
            size_position(
                equity=100,
                price=100,
                stop_distance=1,
                available_cash=True,
            )
        with self.assertRaises(ValueError):
            size_position(
                equity=100,
                price=100,
                stop_distance=1,
                limits=RiskLimits(fee_rate=float("nan")),
            )

    def test_peak_drawdown_limit_blocks_new_risk(self):
        result = size_position(
            equity=91.99,
            price=100,
            stop_distance=1,
            peak_equity=100,
            available_cash=91.99,
        )
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "drawdown kill switch active")

    def test_futures_sizing_uses_equity_stop_precision_and_portfolio_caps(self):
        result = size_futures_order(
            equity=100,
            available_margin=100,
            reserved_margin=0,
            price=10_000,
            stop_distance=100,
            leverage=5,
            current_exposure=20,
            quantity_step=0.001,
            minimum_quantity=0.001,
            minimum_notional=5,
        )
        self.assertTrue(result["allowed"])
        self.assertEqual(result["notional"], Decimal(10))
        self.assertEqual(result["quantity"], Decimal("0.001"))
        self.assertEqual(result["required_margin"], Decimal(2))

        exhausted = size_futures_order(
            equity=100,
            available_margin=100,
            reserved_margin=0,
            price=10_000,
            stop_distance=100,
            leverage=5,
            current_exposure=29.6,
            quantity_step=0.001,
            minimum_quantity=0.001,
            minimum_notional=5,
        )
        self.assertFalse(exhausted["allowed"])
        self.assertEqual(
            exhausted["reason"],
            "below exchange minimum notional or available capital",
        )

    def test_futures_sizes_compound_with_decimal_equity(self):
        sizes = [
            size_futures_order(
                equity=Decimal(equity), available_margin=Decimal(equity),
                reserved_margin=Decimal(0), price=Decimal(10),
                stop_distance=Decimal("0.1"), leverage=Decimal(2),
                current_exposure=Decimal(0), quantity_step=Decimal("0.001"),
                minimum_quantity=Decimal("0.001"), minimum_notional=Decimal(5),
            )["notional"]
            for equity in ("100", "160", "80")
        ]
        self.assertEqual(sizes, [Decimal(10), Decimal(16), Decimal(8)])
        self.assertTrue(all(isinstance(value, Decimal) for value in sizes))

    def test_futures_size_accounts_for_entry_fee_and_minimum_floor(self):
        base = {
            "equity": 100, "available_margin": "3", "reserved_margin": 0, "price": 10,
            "stop_distance": "0.1", "leverage": 2, "current_exposure": 0,
            "quantity_step": "0.001", "minimum_quantity": "0.001",
            "minimum_notional": "1",
        }
        sized = size_futures_order(**base)
        self.assertTrue(sized["allowed"])
        self.assertLessEqual(
            sized["required_margin"] + sized["notional"] * Decimal("0.001"),
            Decimal(3),
        )
        base["available_margin"] = "2"
        self.assertFalse(size_futures_order(**base)["allowed"])

    def test_futures_risk_rejects_negative_or_missing_reference_inputs(self):
        base = {
            "equity": 100, "available_margin": 100, "reserved_margin": 0,
            "proposed_notional": 10, "leverage": 2, "spread_bps": 1,
            "liquidity_usd": 2_000_000, "data_age_seconds": 1,
            "exchange_connected": True, "open_position_count": 0,
            "current_exposure": 0, "correlated_exposure": 0,
            "day_start_equity": 100, "peak_equity": 100,
        }
        for field in (
            "spread_bps", "liquidity_usd", "data_age_seconds",
            "open_position_count", "current_exposure", "correlated_exposure",
            "day_start_equity", "peak_equity",
        ):
            with self.subTest(field=field):
                self.assertFalse(validate_futures_order(
                    **{**base, field: -1}
                )["allowed"])
        self.assertFalse(validate_futures_order(
            **{**base, "proposed_notional": 4}
        )["allowed"])
        self.assertFalse(validate_futures_order(
            **{**base, "exchange_connected": "yes"}
        )["allowed"])


if __name__ == "__main__":
    unittest.main()
