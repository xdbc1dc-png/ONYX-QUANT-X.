"""Deterministic indicators. All functions use only data available at each row."""
import math
import pandas as pd

REQUIRED = {"open","high","low","close","volume"}

def validate_ohlcv(df):
    if not isinstance(df, pd.DataFrame) or not REQUIRED.issubset(df.columns):
        raise ValueError("OHLCV DataFrame requires open, high, low, close, volume")
    x=df.copy()
    for c in REQUIRED: x[c]=pd.to_numeric(x[c], errors="coerce")
    if x[list(REQUIRED)].isna().any().any(): raise ValueError("OHLCV contains missing/non-numeric values")
    if not x.index.is_monotonic_increasing or x.index.has_duplicates: raise ValueError("timestamps must be sorted and unique")
    if (x[["open","high","low","close"]] <= 0).any().any() or (x.volume < 0).any():
        raise ValueError("prices must be positive and volume nonnegative")
    if (x.high < x[["open","low","close"]].max(axis=1)).any() or (x.low > x[["open","high","close"]].min(axis=1)).any():
        raise ValueError("invalid OHLC candle bounds")
    return x

def ema(s, n): return s.ewm(span=n, adjust=False, min_periods=n).mean()

def rsi(s, n=14):
    if n < 2: raise ValueError("RSI period must be >= 2")
    d=s.diff(); up=d.clip(lower=0).ewm(alpha=1/n, adjust=False, min_periods=n).mean()
    dn=(-d.clip(upper=0)).ewm(alpha=1/n, adjust=False, min_periods=n).mean()
    out=100-100/(1+up/dn.replace(0,float("nan")))
    out=out.mask((dn==0)&(up>0),100).mask((dn==0)&(up==0),50)
    return out

def atr(df,n=14):
    prev=df.close.shift(1)
    tr=pd.concat([df.high-df.low,(df.high-prev).abs(),(df.low-prev).abs()],axis=1).max(axis=1)
    return tr.ewm(alpha=1/n, adjust=False, min_periods=n).mean()

def enrich(df):
    x=validate_ohlcv(df)
    x["ema_fast"]=ema(x.close,9); x["ema_slow"]=ema(x.close,21)
    x["ema_20"]=ema(x.close,20); x["ema_50"]=ema(x.close,50)
    x["rsi"]=rsi(x.close); x["atr"]=atr(x)
    x["ret_5"]=x.close.pct_change(5); x["ret_12"]=x.close.pct_change(12)
    x["vol_sma"]=x.volume.rolling(20,min_periods=20).mean()
    x["vol_ratio"]=x.volume/x.vol_sma.replace(0,float("nan"))
    mid=x.close.rolling(20,min_periods=20).mean()
    sd=x.close.rolling(20,min_periods=20).std(ddof=0)
    x["bb_z"]=(x.close-mid)/sd.replace(0,float("nan"))
    x["prior_high"]=x.high.rolling(20,min_periods=20).max().shift(1)
    x["prior_low"]=x.low.rolling(20,min_periods=20).min().shift(1)
    x["trend_strength"]=(x.ema_20-x.ema_50).abs()/x.atr.replace(0,float("nan"))
    return x.replace([float("inf"),-float("inf")],float("nan"))
