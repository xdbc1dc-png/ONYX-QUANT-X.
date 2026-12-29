"""Blueprint strategy tests (Strategy 1-9 spec vs implementation).

Each new strategy must: fire on its textbook completed-bar pattern with a
positive 1.5xATR stop, stay flat on a flat market, and never raise on short
data. Scores are heuristic strengths, never probabilities.
"""
import unittest

import pandas as pd

from onyx_quantx.indicators import enrich
from onyx_quantx.strategies import (
    ema_crossover,
    macd_momentum,
    rsi_momentum,
    support_resistance_retest,
    trend_following,
    vwap_reversion,
)


def frame(closes, vols=None):
    c = [float(v) for v in closes]
    return pd.DataFrame({
        "open": c,
        "high": [v * 1.001 for v in c],
        "low": [v * 0.999 for v in c],
        "close": c,
        "volume": vols if vols is not None else [100.0] * len(c),
    })


def rising(n=260, start=100.0, step=0.3):
    return [start + i * step for i in range(n)]


def falling(n=260, start=200.0, step=0.3):
    return [start - i * step for i in range(n)]


def pullback_resume(vol_spike_at_end=True):
    """Uptrend, pullback below EMA9/21 (RSI dips under 50), then resume.
    Volume spikes on the resume bars so volume confirmation can pass."""
    closes = [100 + i * 0.25 for i in range(150)]
    top = closes[-1]
    closes += [top - 0.8 * (k + 1) for k in range(8)]
    base = closes[-1]
    closes += [base + 0.9 * (k + 1) for k in range(15)]
    vols = [100.0] * len(closes)
    if vol_spike_at_end:
        for i in range(158, len(closes)):
            vols[i] = 250.0
    return closes, vols


class TrendFollowingTests(unittest.TestCase):
    def test_bullish_alignment_fires_buy(self):
        r = frame(rising())
        s = trend_following({"1m": r, "5m": r, "15m": r, "1h": r})
        self.assertEqual(s.side, "buy")
        self.assertGreater(s.stop_distance, 0)

    def test_bearish_alignment_fires_sell(self):
        f = frame(falling())
        s = trend_following({"1m": f, "5m": f, "15m": f, "1h": f})
        self.assertEqual(s.side, "sell")
        self.assertGreater(s.stop_distance, 0)

    def test_disagreeing_higher_timeframes_rejected(self):
        r, f = frame(rising()), frame(falling())
        s = trend_following({"1m": r, "5m": r, "15m": f, "1h": r})
        self.assertEqual(s.side, "flat")

    def test_flat_market_stays_flat(self):
        flat = frame([100.0] * 260)
        s = trend_following({"1m": flat, "5m": flat, "15m": flat, "1h": flat})
        self.assertEqual(s.side, "flat")

    def test_missing_timeframe_stays_flat(self):
        r = frame(rising())
        self.assertEqual(trend_following({"15m": r, "1h": r}).side, "flat")


class CrossoverMomentumTests(unittest.TestCase):
    def test_ema_crossover_fires_on_pullback_resume(self):
        closes, vols = pullback_resume()
        fired = []
        for n in range(150, len(closes) + 1):
            s = ema_crossover(frame(closes[:n], vols[:n]))
            if s.side != "flat":
                fired.append(s)
                break
        self.assertTrue(fired, "EMA crossover never fired on resume pattern")
        self.assertEqual(fired[0].side, "buy")
        self.assertGreater(fired[0].stop_distance, 0)

    def test_rsi_momentum_fires_on_pullback_resume(self):
        closes, vols = pullback_resume()
        fired = []
        for n in range(150, len(closes) + 1):
            s = rsi_momentum(frame(closes[:n], vols[:n]))
            if s.side != "flat":
                fired.append(s)
                break
        self.assertTrue(fired, "RSI momentum never fired on resume pattern")
        self.assertEqual(fired[0].side, "buy")
        self.assertGreater(fired[0].stop_distance, 0)

    def test_macd_fires_on_dip_recovery(self):
        closes = [100 + i * 0.4 for i in range(150)]
        top = closes[-1]
        closes += [top - 2.0 * (k + 1) / 6 for k in range(6)]
        base = closes[-1]
        closes += [base + 0.5 * (k + 1) for k in range(25)]
        fired = []
        for n in range(150, len(closes) + 1):
            s = macd_momentum(frame(closes[:n]))
            if s.side == "buy":
                fired.append(s)
                break
        self.assertTrue(fired, "MACD never fired on dip recovery")
        self.assertEqual(fired[0].side, "buy")

    def test_flat_market_all_flat(self):
        flat = frame([100.0] * 260)
        for fn in (ema_crossover, rsi_momentum, macd_momentum):
            self.assertEqual(fn(flat).side, "flat", fn.__name__)

    def test_short_data_never_raises(self):
        short = frame([100.0, 101.0, 102.0])
        for fn in (ema_crossover, rsi_momentum, macd_momentum):
            self.assertEqual(fn(short).side, "flat", fn.__name__)


class ReversionRetestTests(unittest.TestCase):
    def test_vwap_reversion_fires_on_drop_and_reclaim(self):
        closes = [100.0] * 120 + [100 - 6.0 * (k + 1) / 10 for k in range(10)]
        closes += [94.0 + 8.0 * (k + 1) / 8 for k in range(8)]
        fired = []
        for n in range(120, len(closes) + 1):
            s = vwap_reversion(frame(closes[:n]))
            if s.side != "flat":
                fired.append(s)
                break
        self.assertTrue(fired, "VWAP reversion never fired")
        self.assertEqual(fired[0].side, "buy")
        self.assertGreater(fired[0].stop_distance, 0)

    def test_support_resistance_retest_fires(self):
        closes = [100.5 + ((i % 4) - 1.5) * 0.3 for i in range(120)]
        closes += [101.6, 101.1, 102.2]  # break, retest hold, confirm
        s = support_resistance_retest(frame(closes))
        self.assertEqual(s.side, "buy")
        self.assertGreater(s.stop_distance, 0)

    def test_flat_market_stays_flat(self):
        flat = frame([100.0] * 260)
        self.assertEqual(vwap_reversion(flat).side, "flat")
        self.assertEqual(support_resistance_retest(flat).side, "flat")


class IndicatorTests(unittest.TestCase):
    def test_enrich_adds_blueprint_columns(self):
        x = enrich(frame(rising()))
        for col in ("ema_200", "adx", "macd", "macd_signal", "macd_hist", "vwap"):
            self.assertIn(col, x.columns)
        self.assertTrue(x["adx"].iloc[-1] > 20)  # strong trend

    def test_stop_distance_is_one_and_half_atr(self):
        closes, vols = pullback_resume()
        x = enrich(frame(closes, vols))
        atr = float(x["atr"].iloc[-1])
        for n in range(150, len(closes) + 1):
            s = ema_crossover(frame(closes[:n], vols[:n]))
            if s.side != "flat":
                expected = 1.5 * float(enrich(frame(closes[:n], vols[:n]))["atr"].iloc[-1])
                self.assertAlmostEqual(s.stop_distance, expected, places=6)
                self.assertGreater(atr, 0)
                break
        else:
            self.fail("EMA crossover never fired")


if __name__ == "__main__":
    unittest.main()
