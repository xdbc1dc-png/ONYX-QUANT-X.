"""Six explainable research signals. Scores are heuristic strengths, never probabilities."""
import math
from dataclasses import dataclass

from .indicators import enrich


@dataclass(frozen=True)
class Signal:
    strategy: str
    side: str                 # buy, sell, flat
    score: float              # [0,1], heuristic
    reason: str
    stop_distance: float
    def __post_init__(self):
        if self.side not in {"buy","sell","flat"}: raise ValueError("invalid side")
        if (
            isinstance(self.score, bool)
            or not isinstance(self.score, (int, float))
            or not math.isfinite(self.score)
            or not 0 <= self.score <= 1
        ):
            raise ValueError("score must be finite and in [0,1]")
        if (
            isinstance(self.stop_distance, bool)
            or not isinstance(self.stop_distance, (int, float))
            or not math.isfinite(self.stop_distance)
            or self.stop_distance < 0
        ):
            raise ValueError("stop distance must be finite and nonnegative")

def _flat(name, reason, atr=0): return Signal(name,"flat",0,reason,float(atr) if atr==atr else 0)

def momentum(df):
    x=enrich(df); 
    if len(x)<55 or x.iloc[-1][["ema_fast","ema_slow","rsi","atr"]].isna().any(): return _flat("momentum","insufficient warm-up")
    a=x.iloc[-1]
    if a.ema_fast>a.ema_slow and a.close>a.ema_fast and a.rsi>52:
        return Signal("momentum","buy",min(.90,.55+(a.rsi-52)/100),"EMA 9>21, close above EMA9, RSI>52",a.atr)
    if a.ema_fast<a.ema_slow and a.close<a.ema_fast and a.rsi<48:
        return Signal("momentum","sell",min(.90,.55+(48-a.rsi)/100),"EMA 9<21, close below EMA9, RSI<48",a.atr)
    return _flat("momentum","trend/momentum conditions not aligned",a.atr)

def mean_reversion(df):
    x=enrich(df)
    if len(x)<55: return _flat("mean_reversion","insufficient warm-up")
    a=x.iloc[-1]
    if pd_isna(a.bb_z) or pd_isna(a.rsi): return _flat("mean_reversion","indicator unavailable",a.atr)
    # Only trade counter-moves when slow EMA context is not strongly opposed.
    if a.bb_z < -1.8 and a.rsi<32 and a.close>=a.ema_50:
        return Signal("mean_reversion","buy",.70,"close below 20-bar band; RSI<32; above EMA50",a.atr)
    if a.bb_z > 1.8 and a.rsi>68 and a.close<=a.ema_50:
        return Signal("mean_reversion","sell",.70,"close above 20-bar band; RSI>68; below EMA50",a.atr)
    return _flat("mean_reversion","no qualified statistical stretch",a.atr)

def pd_isna(v):
    try:
        import pandas as pd
        return bool(pd.isna(v))
    except Exception: return True

def breakout(df):
    x=enrich(df)
    if len(x)<55: return _flat("breakout","insufficient warm-up")
    a=x.iloc[-1]
    if pd_isna(a.prior_high) or pd_isna(a.prior_low) or pd_isna(a.vol_ratio): return _flat("breakout","indicator unavailable",a.atr)
    if a.close>a.prior_high and a.vol_ratio>1.2:
        return Signal("breakout","buy",.72,"close broke prior 20-bar high with volume >1.2x",a.atr)
    if a.close<a.prior_low and a.vol_ratio>1.2:
        return Signal("breakout","sell",.72,"close broke prior 20-bar low with volume >1.2x",a.atr)
    return _flat("breakout","no confirmed range break",a.atr)

def volatility_expansion(df):
    x=enrich(df)
    if len(x)<80: return _flat("volatility_expansion","insufficient warm-up")
    a=x.iloc[-1]; width=(x.close.rolling(20).std(ddof=0)/x.close.rolling(20).mean()).iloc[-1]
    prior=(x.close.rolling(20).std(ddof=0)/x.close.rolling(20).mean()).iloc[-61:-1]
    if pd_isna(width) or len(prior.dropna())<30: return _flat("volatility_expansion","volatility baseline unavailable",a.atr)
    expanding=width>prior.quantile(.70)
    if expanding and a.ret_5>.003 and a.close>a.ema_20 and a.vol_ratio>1.2:
        return Signal("volatility_expansion","buy",.68,"volatility expansion with positive 5-bar return and volume",a.atr)
    if expanding and a.ret_5<-.003 and a.close<a.ema_20 and a.vol_ratio>1.2:
        return Signal("volatility_expansion","sell",.68,"volatility expansion with negative 5-bar return and volume",a.atr)
    return _flat("volatility_expansion","no directional volatility expansion",a.atr)

def multi_timeframe(df_by_tf):
    """Require aligned completed-bar EMA trend on 5m, 15m, 1h; returns alignment signal."""
    required=("5m","15m","1h")
    if any(k not in df_by_tf for k in required): return _flat("multi_timeframe","missing 5m/15m/1h candles")
    dirs=[]
    for tf in required:
        x=enrich(df_by_tf[tf])
        if len(x)<55: return _flat("multi_timeframe",f"{tf} insufficient warm-up")
        a=x.iloc[-1]
        dirs.append(1 if a.ema_fast>a.ema_slow else -1 if a.ema_fast<a.ema_slow else 0)
    if all(v==1 for v in dirs): return Signal("multi_timeframe","buy",.80,"5m/15m/1h EMA alignment bullish",0)
    if all(v==-1 for v in dirs): return Signal("multi_timeframe","sell",.80,"5m/15m/1h EMA alignment bearish",0)
    return _flat("multi_timeframe",f"timeframes disagree: {dirs}")

def orderbook_imbalance(book, levels=10, threshold=.15):
    """Depth-weighted quote notional imbalance; reject malformed/crossed/stale books upstream."""
    try:
        bids=(book or {}).get("bids",[])[:levels]; asks=(book or {}).get("asks",[])[:levels]
        if not bids or not asks: return _flat("orderbook","missing bid or ask")
        best_bid=float(bids[0][0]); best_ask=float(asks[0][0])
        if not (best_bid>0 and best_ask>=best_bid): return _flat("orderbook","invalid or crossed book")
        b=sum(float(p)*float(q) for p,q,*_ in bids if float(p)>0 and float(q)>0)
        a=sum(float(p)*float(q) for p,q,*_ in asks if float(p)>0 and float(q)>0)
        if b+a<=0: return _flat("orderbook","empty depth")
        imb=(b-a)/(b+a)
        if imb>=threshold: return Signal("orderbook","buy",min(.90,.55+imb),"quote-notional bid depth imbalance",0)
        if imb<=-threshold: return Signal("orderbook","sell",min(.90,.55+abs(imb)),"quote-notional ask depth imbalance",0)
        return _flat("orderbook",f"balanced depth imbalance {imb:.3f}")
    except (TypeError,ValueError,IndexError): return _flat("orderbook","malformed order book")

def _stop(atr):
    """Blueprint stop distance: 1.5 x ATR(14). NaN-safe (returns 0 = no executable stop)."""
    try:
        value=float(atr)
    except (TypeError,ValueError):
        return 0
    return 1.5*value if math.isfinite(value) and value>0 else 0

def _nan(v):
    try:
        return not math.isfinite(float(v))
    except (TypeError,ValueError):
        return True

def trend_following(df_by_tf):
    """Blueprint Strategy 1: EMA20>EMA50>EMA200 + ADX>20 on 15m/1h, trigger on 1m/5m.
    No strong opposing higher-timeframe trend. Score is heuristic, never a probability."""
    required=("5m","15m","1h")
    if any(k not in df_by_tf for k in required): return _flat("trend_following","missing 5m/15m/1h candles")
    higher={}
    for tf in ("15m","1h"):
        x=enrich(df_by_tf[tf])
        if len(x)<210: return _flat("trend_following",f"{tf} insufficient warm-up for EMA200")
        a=x.iloc[-1]
        if _nan(a.ema_20) or _nan(a.ema_50) or _nan(a.ema_200) or _nan(a.adx):
            return _flat("trend_following",f"{tf} indicator unavailable",a.atr)
        higher[tf]=a
    if all(h.ema_20>h.ema_50>h.ema_200 and h.adx>20 for h in higher.values()):
        side="buy"; reason="15m/1h EMA20>50>200, ADX>20 bullish"
    elif all(h.ema_20<h.ema_50<h.ema_200 and h.adx>20 for h in higher.values()):
        side="sell"; reason="15m/1h EMA20<50<200, ADX>20 bearish"
    else:
        return _flat("trend_following","higher timeframes disagree or ADX<=20",higher["15m"].atr)
    # Entry trigger: 5m EMA alignment, else 1m EMA alignment.
    trigger_atr=0
    for tf in ("5m","1m"):
        if tf not in df_by_tf: continue
        x=enrich(df_by_tf[tf])
        if len(x)<55: continue
        a=x.iloc[-1]; trigger_atr=a.atr
        if _nan(a.ema_fast) or _nan(a.ema_slow): continue
        aligned=(a.ema_fast>a.ema_slow) if side=="buy" else (a.ema_fast<a.ema_slow)
        if aligned:
            return Signal("trend_following",side,.78,f"{reason}; {tf} EMA9/21 trigger",_stop(a.atr))
    return _flat("trend_following","no 1m/5m entry trigger",trigger_atr)

def ema_crossover(df):
    """Blueprint Strategy 2: EMA9/21 cross with price vs EMA50 + volume confirmation.
    A cross against the EMA50 trend itself is already rejected by the
    price-vs-EMA50 confirmation (blueprint: 'insufficient if the higher-
    timeframe trend strongly opposes it'); no extra strength filter."""
    x=enrich(df)
    if len(x)<55: return _flat("ema_crossover","insufficient warm-up")
    a=x.iloc[-1]; b=x.iloc[-2]
    cols=["ema_fast","ema_slow","ema_50","close","vol_ratio","atr"]
    if any(_nan(a[c]) for c in cols) or any(_nan(b[c]) for c in ("ema_fast","ema_slow")):
        return _flat("ema_crossover","indicator unavailable",a.atr)
    crossed_up=b.ema_fast<=b.ema_slow and a.ema_fast>a.ema_slow
    crossed_down=b.ema_fast>=b.ema_slow and a.ema_fast<a.ema_slow
    if crossed_up and a.close>a.ema_50 and a.vol_ratio>1.0:
        return Signal("ema_crossover","buy",.72,"EMA9 crossed above EMA21; price>EMA50; volume confirms",_stop(a.atr))
    if crossed_down and a.close<a.ema_50 and a.vol_ratio>1.0:
        return Signal("ema_crossover","sell",.72,"EMA9 crossed below EMA21; price<EMA50; volume confirms",_stop(a.atr))
    return _flat("ema_crossover","no confirmed EMA crossover",a.atr)

def rsi_momentum(df):
    """Blueprint Strategy 3: RSI14 cross of 50 (not oversold/overbought extremes),
    price vs EMA50, volume confirmation."""
    x=enrich(df)
    if len(x)<55: return _flat("rsi_momentum","insufficient warm-up")
    a=x.iloc[-1]; b=x.iloc[-2]
    if any(_nan(a[c]) for c in ("rsi","ema_50","close","vol_ratio","atr")) or _nan(b.rsi):
        return _flat("rsi_momentum","indicator unavailable",a.atr)
    if b.rsi<=50<a.rsi and a.rsi<70 and a.close>a.ema_50 and a.vol_ratio>1.0:
        return Signal("rsi_momentum","buy",.70,"RSI crossed above 50 (<70); price>EMA50; volume confirms",_stop(a.atr))
    if b.rsi>=50>a.rsi and a.rsi>30 and a.close<a.ema_50 and a.vol_ratio>1.0:
        return Signal("rsi_momentum","sell",.70,"RSI crossed below 50 (>30); price<EMA50; volume confirms",_stop(a.atr))
    return _flat("rsi_momentum","no RSI 50 cross with confirmation",a.atr)

def macd_momentum(df):
    """Blueprint Strategy 4: MACD(12,26,9) cross of signal line, histogram sign agrees."""
    x=enrich(df)
    if len(x)<60: return _flat("macd_momentum","insufficient warm-up")
    a=x.iloc[-1]; b=x.iloc[-2]
    if any(_nan(a[c]) for c in ("macd","macd_signal","macd_hist","atr")) or _nan(b.macd) or _nan(b.macd_signal):
        return _flat("macd_momentum","indicator unavailable",a.atr)
    if b.macd<=b.macd_signal and a.macd>a.macd_signal and a.macd_hist>0:
        return Signal("macd_momentum","buy",.70,"MACD crossed above signal; histogram positive",_stop(a.atr))
    if b.macd>=b.macd_signal and a.macd<a.macd_signal and a.macd_hist<0:
        return Signal("macd_momentum","sell",.70,"MACD crossed below signal; histogram negative",_stop(a.atr))
    return _flat("macd_momentum","no MACD signal cross",a.atr)

def vwap_reversion(df):
    """Blueprint Strategy 6: material deviation from VWAP, momentum weakening,
    reclaim/loss confirmation. Requires cumulative volume (vol_ratio available)."""
    x=enrich(df)
    if len(x)<55: return _flat("vwap_reversion","insufficient warm-up")
    a=x.iloc[-1]; b=x.iloc[-2]
    if any(_nan(a[c]) for c in ("vwap","prev_vwap","close","atr")) or _nan(b.close):
        return _flat("vwap_reversion","indicator unavailable",a.atr)
    dev=(a.close-a.vwap)/a.vwap if a.vwap>0 else float("nan")
    if _nan(dev): return _flat("vwap_reversion","indicator unavailable",a.atr)
    # LONG: was materially below VWAP, now reclaims it (or prior close did) with improving momentum.
    below_prev=(b.close-b.vwap)/b.vwap if b.vwap>0 else float("nan")
    above_prev=(b.close-b.vwap)/b.vwap if b.vwap>0 else float("nan")
    if dev<-0.002 and (a.close>=a.vwap or below_prev<-0.002) and a.ret_5>0:
        # Require actual reclaim or a clear bounce off the deviation extreme.
        if a.close>=a.vwap or (not _nan(a.prev_close) and a.close>a.prev_close and dev>-0.01):
            return Signal("vwap_reversion","buy",.66,"below VWAP, selling momentum weakening, reclaim/bounce",_stop(a.atr))
    if dev>0.002 and (a.close<=a.vwap or above_prev>0.002) and a.ret_5<0:
        if a.close<=a.vwap or (not _nan(a.prev_close) and a.close<a.prev_close and dev<0.01):
            return Signal("vwap_reversion","sell",.66,"above VWAP, buying momentum weakening, loss/rejection",_stop(a.atr))
    return _flat("vwap_reversion","no qualified VWAP deviation/reclaim",a.atr)

def support_resistance_retest(df):
    """Blueprint Strategy 8: prior-high/low break, retest hold, confirmation candle.
    Uses only completed bars: break at t-2, retest at t-1, confirm at t."""
    x=enrich(df)
    if len(x)<80: return _flat("support_resistance_retest","insufficient warm-up")
    a=x.iloc[-1]; b=x.iloc[-2]; c=x.iloc[-3]
    cols=["prior_high","prior_low","close","atr"]
    if any(_nan(a[col]) for col in cols) or _nan(b.close) or _nan(c.close) or _nan(c.prior_high) or _nan(c.prior_low):
        return _flat("support_resistance_retest","indicator unavailable",a.atr)
    level_high=float(c.prior_high); level_low=float(c.prior_low)
    # LONG: c closed above prior resistance, b retested (low near level, close held above), a confirms up.
    if c.close>level_high and b.low>=level_high*0.998 and b.close>=level_high and a.close>b.close and a.close>level_high:
        return Signal("support_resistance_retest","buy",.74,"resistance broken, retest held as support, bullish confirmation",_stop(a.atr))
    # SHORT: c closed below prior support, b retested (high near level, close held below), a confirms down.
    if c.close<level_low and b.high<=level_low*1.002 and b.close<=level_low and a.close<b.close and a.close<level_low:
        return Signal("support_resistance_retest","sell",.74,"support broken, retest held as resistance, bearish confirmation",_stop(a.atr))
    return _flat("support_resistance_retest","no confirmed break-retest-hold",a.atr)

def arbitrage_diagnostic(buy_ask, sell_bid, buy_fee, sell_fee, buy_slippage, sell_slippage,
                         buy_fx=1.0, sell_fx=1.0, min_edge_bps=5.0):
    """Spot cross-venue diagnostic only; cannot prove atomic/hedged execution."""
    vals=[buy_ask,sell_bid,buy_fee,sell_fee,buy_slippage,sell_slippage,buy_fx,sell_fx]
    if any(not isinstance(v,(int,float)) or not __import__("math").isfinite(v) for v in vals):
        raise ValueError("arbitrage inputs must be finite numbers")
    if min(buy_ask,sell_bid,buy_fx,sell_fx)<=0 or min(buy_fee,sell_fee,buy_slippage,sell_slippage)<0:
        raise ValueError("invalid arbitrage price, FX or cost")
    buy=buy_ask*buy_fx*(1+buy_fee+buy_slippage)
    sell=sell_bid*sell_fx*(1-sell_fee-sell_slippage)
    edge=(sell/buy-1)*10000
    return {"net_edge_bps_est":edge,"status":"POTENTIAL_EDGE" if edge>=min_edge_bps else "NO_EDGE",
            "execution_verified":False,"warning":"diagnostic only; depth, latency, transfer/hedge and legging are not verified"}

def ensemble(parts, min_agreement=2, threshold=.20):
    if (
        isinstance(min_agreement, bool)
        or not isinstance(min_agreement, int)
        or min_agreement < 1
    ):
        raise ValueError("min_agreement must be a positive integer")
    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or not math.isfinite(threshold)
        or not 0 <= threshold <= 1
    ):
        raise ValueError("threshold must be finite and in [0,1]")

    correlated_trend = {
        "momentum", "breakout", "volatility_expansion", "multi_timeframe",
        "trend_following", "ema_crossover", "macd_momentum",
        "support_resistance_retest",
    }
    # mean_reversion, vwap_reversion (counter-trend family), rsi_momentum and
    # orderbook each vote independently; trend family votes average internally
    # so correlated trend signals cannot outvote independent confirmations.
    groups = {}
    signal_groups = {}
    for name, signal in parts.items():
        if signal.side not in {"buy", "sell"}:
            continue
        group = "trend" if signal.strategy in correlated_trend else signal.strategy
        signal_groups[name] = group
        groups.setdefault(group, []).append(
            signal.score * (1 if signal.side == "buy" else -1)
        )

    if len(groups) < min_agreement:
        return Signal(
            "ensemble", "flat", 0,
            "insufficient independent directional agreement", 0
        )

    # Average correlated votes inside each family before combining families.
    independent_votes = [sum(votes) / len(votes) for votes in groups.values()]
    average = sum(independent_votes) / len(independent_votes)

    if average == 0 or abs(average) < threshold:
        return Signal(
            "ensemble", "flat", abs(average),
            "strategy conflict or weak consensus", 0
        )

    side = "buy" if average > 0 else "sell"
    direction = 1 if side == "buy" else -1
    supporting_groups = {
        group for group, votes in groups.items()
        if (sum(votes) / len(votes)) * direction > 0
    }

    aligned_stops = [
        signal.stop_distance
        for name, signal in parts.items()
        if signal.side == side
        and signal.stop_distance > 0
        and signal_groups.get(name) in supporting_groups
    ]

    if not aligned_stops:
        return Signal(
            "ensemble", "flat", abs(average),
            "no aligned executable stop", 0
        )

    return Signal(
        "ensemble",
        side,
        min(1, abs(average)),
        "; ".join(
            f"{name}={signal.side}:{signal.score:.2f}"
            for name, signal in parts.items()
        ),
        max(aligned_stops)
    )
