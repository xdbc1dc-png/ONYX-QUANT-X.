import unittest

from onyx_quantx.risk import (
    FuturesRiskLimits,
    RiskLimits,
    size_futures_order,
    size_position,
    validate_futures_order,
)


class AllocatorTests(unittest.TestCase):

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
        self.assertAlmostEqual(approved["required_margin"], 3.2)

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
        self.assertAlmostEqual(result["notional"], 10.0)
        self.assertAlmostEqual(result["quantity"], 0.001)
        self.assertAlmostEqual(result["required_margin"], 2.0)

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


if __name__ == "__main__":
    unittest.main()
