import unittest

from onyx_quantx.risk import RiskLimits, size_position


class AllocatorTests(unittest.TestCase):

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


if __name__ == "__main__":
    unittest.main()
