import unittest
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
