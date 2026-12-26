import unittest

import pandas as pd

from onyx_quantx.backtest import (
    BacktestSignal,
    backtest,
    chronological_splits,
    parameter_sensitivity,
    walk_forward,
)


def candles(rows):
    return pd.DataFrame(
        rows,
        columns=["open", "high", "low", "close", "volume"],
        index=pd.RangeIndex(len(rows)),
    )


class BacktestTests(unittest.TestCase):
    def test_signal_fills_on_next_open_and_stop_wins_same_bar_tie(self):
        data = candles([
            (100, 101, 99, 100, 10),
            (110, 125, 89, 115, 10),
            (115, 116, 114, 115, 10),
        ])
        seen_ends = []

        def signal_fn(history):
            seen_ends.append(history.index[-1])
            if len(history) == 1:
                return BacktestSignal("buy", 10, "test")
            return None

        result = backtest(data, signal_fn, periods_per_year=10)

        self.assertEqual(seen_ends, [0, 1])
        self.assertEqual(result["trades"][0]["opened_at"], 1)
        self.assertEqual(result["trades"][0]["reason"], "stop_loss")
        self.assertAlmostEqual(result["trades"][0]["entry_price"], 110.055)
        self.assertLess(result["trades"][0]["net_pnl"], 0)

    def test_trade_costs_are_recorded_and_metrics_cover_benchmark(self):
        data = candles([
            (100, 101, 99, 100, 10),
            (100, 130, 99, 125, 10),
            (125, 126, 124, 125, 10),
        ])

        def signal_fn(history):
            return BacktestSignal("buy", 5) if len(history) == 1 else None

        result = backtest(data, signal_fn, periods_per_year=10)
        metrics = result["metrics"]
        self.assertGreater(metrics["fees_paid"], 0)
        self.assertGreater(metrics["slippage_paid"], 0)
        self.assertEqual(metrics["benchmark_return_pct"], 25)
        self.assertEqual(metrics["trade_count"], 1)
        self.assertGreater(metrics["ending_equity"], 100)

    def test_chronological_splits_do_not_shuffle_or_overlap(self):
        splits = chronological_splits(12, train_size=6, test_size=2)
        self.assertEqual(
            [(part[0].stop, part[1].start, part[1].stop) for part in splits],
            [(6, 6, 8), (8, 8, 10), (10, 10, 12)],
        )
        with self.assertRaises(ValueError):
            chronological_splits(5, train_size=4, test_size=2)

    def test_walk_forward_factory_only_sees_prior_training_rows(self):
        data = candles([
            (100 + i, 102 + i, 99 + i, 101 + i, 10)
            for i in range(9)
        ])
        observed_train_ends = []

        def factory(training):
            observed_train_ends.append(training.index[-1])
            return lambda history: None

        report = walk_forward(
            data,
            factory,
            train_size=3,
            test_size=2,
            periods_per_year=10,
        )

        self.assertEqual(observed_train_ends, [2, 4, 6])
        self.assertEqual(len(report["folds"]), 3)
        self.assertEqual(report["metrics"]["trade_count"], 0)

    def test_walk_forward_uses_train_history_and_enters_first_test_open(self):
        data = candles([
            (100 + i, 102 + i, 99 + i, 101 + i, 10)
            for i in range(8)
        ])
        callback_history = []

        def factory(training):
            training_end = training.index[-1]

            def signal(history):
                callback_history.append(tuple(history.index))
                if history.index[-1] == training_end:
                    return BacktestSignal("buy", 5, "warmup")
                return None

            return signal

        report = walk_forward(
            data,
            factory,
            train_size=4,
            test_size=4,
            periods_per_year=10,
        )

        self.assertEqual(callback_history[0], (0, 1, 2, 3))
        self.assertEqual(report["trades"][0]["opened_at"], 4)
        self.assertEqual(report["trades"][0]["strategy"], "warmup")

    def test_parameter_sensitivity_keeps_each_parameter_report(self):
        data = candles([
            (100, 101, 99, 100, 10),
            (100, 101, 99, 100, 10),
        ])

        reports = parameter_sensitivity(
            data,
            lambda threshold: (lambda history: None),
            [{"threshold": 0.1}, {"threshold": 0.2}],
            periods_per_year=10,
        )

        self.assertEqual(
            [report["parameters"]["threshold"] for report in reports],
            [0.1, 0.2],
        )
        self.assertTrue(all(report["metrics"]["trade_count"] == 0 for report in reports))


if __name__ == "__main__":
    unittest.main()
