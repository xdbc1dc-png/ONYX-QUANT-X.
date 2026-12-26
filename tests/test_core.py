import unittest

import pandas as pd

from onyx_quantx.indicators import enrich, rsi
from onyx_quantx.risk import size_position
from onyx_quantx.strategies import (
    Signal,
    arbitrage_diagnostic,
    ensemble,
    multi_timeframe,
    orderbook_imbalance,
)


def frame(vals):
    return pd.DataFrame({"open":vals,"high":[v*1.01 for v in vals],"low":[v*.99 for v in vals],
                         "close":vals,"volume":[100.0]*len(vals)})

class CoreTests(unittest.TestCase):
    def test_rsi_all_up(self):
        self.assertEqual(float(rsi(pd.Series(range(1,40))).iloc[-1]),100.0)
    def test_rsi_flat(self):
        self.assertEqual(float(rsi(pd.Series([10.0]*40)).iloc[-1]),50.0)
    def test_rsi_all_down(self):
        self.assertEqual(float(rsi(pd.Series(range(40,1,-1))).iloc[-1]),0.0)
    def test_ohlcv_rejects_invalid(self):
        x=frame(list(range(1,70))); x.loc[0,"low"]=100
        with self.assertRaises(ValueError): enrich(x)
    def test_orderbook_notional_imbalance(self):
        s=orderbook_imbalance({"bids":[[100,10]],"asks":[[101,1]]})
        self.assertEqual(s.side,"buy")
    def test_orderbook_reject_crossed(self):
        self.assertEqual(orderbook_imbalance({"bids":[[102,1]],"asks":[[101,1]]}).side,"flat")
    def test_ensemble_requires_agreement(self):
        s=ensemble({"a":Signal("a","buy",.9,"",1)})
        self.assertEqual(s.side,"flat")
    def test_ensemble_conflict(self):
        s=ensemble({"a":Signal("a","buy",.9,"",1),"b":Signal("b","sell",.9,"",1)})
        self.assertEqual(s.side,"flat")
    def test_correlated_trend_signals_are_one_vote(self):
        s=ensemble({
            "momentum":Signal("momentum","buy",.9,"",1),
            "breakout":Signal("breakout","buy",.9,"",1),
            "volatility":Signal("volatility_expansion","buy",.9,"",1),
        })
        self.assertEqual(s.side,"flat")
    def test_signal_rejects_non_finite_score(self):
        with self.assertRaises(ValueError): Signal("test","buy",float("nan"),"",1)
    def test_risk_caps_and_kill_switch(self):
        x=size_position(100,50000,1000)
        self.assertTrue(x["allowed"]); self.assertLessEqual(x["notional"],10)
        y=size_position(90,50000,1000,day_start_equity=100)
        self.assertFalse(y["allowed"])
    def test_risk_rejects_nan(self):
        with self.assertRaises(ValueError): size_position(float("nan"),10,1)
    def test_mtf_requires_all_timeframes(self):
        self.assertEqual(multi_timeframe({"5m":frame(list(range(1,80)))}).side,"flat")
    def test_mtf_confirms_aligned_bullish(self):
        rising=frame([100+i*.5 for i in range(100)])
        s=multi_timeframe({"5m":rising,"15m":rising,"1h":rising})
        self.assertEqual(s.side,"buy")
    def test_mtf_rejects_disagreement(self):
        rising=frame([100+i*.5 for i in range(100)])
        falling=frame([150-i*.5 for i in range(100)])
        s=multi_timeframe({"5m":rising,"15m":falling,"1h":rising})
        self.assertEqual(s.side,"flat")
    def test_arbitrage_costs(self):
        x=arbitrage_diagnostic(100,102,.001,.001,.001,.001)
        self.assertFalse(x["execution_verified"])
    def test_arbitrage_rejects_invalid(self):
        with self.assertRaises(ValueError): arbitrage_diagnostic(0,102,0,0,0,0)
if __name__=="__main__": unittest.main()
