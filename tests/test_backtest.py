import unittest

import pandas as pd

from onyx_quantx.backtest import backtest
from onyx_quantx.strategies import momentum


class BacktestTests(unittest.TestCase):
    def test_backtest_is_deterministic_and_paper_only(self):
        values = [100 + i * 0.25 for i in range(180)]
        frame = pd.DataFrame({
            "open": values,
            "high": [value * 1.01 for value in values],
            "low": [value * 0.99 for value in values],
            "close": values,
            "volume": [100.0] * len(values),
        })

        first = backtest(frame, momentum)
        second = backtest(frame, momentum)

        self.assertEqual(first["final_equity"], second["final_equity"])
        self.assertGreaterEqual(first["trade_count"], 0)
        self.assertGreaterEqual(first["max_drawdown_pct"], 0)
        self.assertIn("limits", first)

    def test_backtest_rejects_missing_columns(self):
        with self.assertRaises(ValueError):
            backtest(pd.DataFrame({"close": [100] * 100}), momentum)


if __name__ == "__main__":
    unittest.main()
