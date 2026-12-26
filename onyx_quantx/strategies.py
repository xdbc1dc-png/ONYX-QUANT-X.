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
        "momentum", "breakout", "volatility_expansion", "multi_timeframe"
    }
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
