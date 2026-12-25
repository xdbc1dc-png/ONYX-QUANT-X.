"""Public market-data adapters only. No private endpoints or order methods."""
import time
import ccxt

class Venue:
    def __init__(self,name,timeout_ms=12000):
        if name not in {"coinbase","bingx"}: raise ValueError("unsupported venue")
        cls=getattr(ccxt,name)
        self.name=name
        self.client=cls({"enableRateLimit":True,"timeout":timeout_ms})
    def markets(self): return self.client.load_markets()
    def snapshot(self,symbol,timeframe="1m",limit=120):
        market=self.client.market(symbol)
        ticker=self.client.fetch_ticker(symbol)
        book=self.client.fetch_order_book(symbol,limit=20)
        candles=self.client.fetch_ohlcv(symbol,timeframe,limit=limit)
        bid=float(ticker.get("bid") or (book["bids"][0][0] if book["bids"] else 0))
        ask=float(ticker.get("ask") or (book["asks"][0][0] if book["asks"] else 0))
        last=float(ticker.get("last") or 0)
        ts=ticker.get("timestamp")
        age=None if ts is None else max(0,time.time()*1000-float(ts))
        if bid<=0 or ask<=0 or ask<bid: raise ValueError("invalid/crossed best quote")
        if age is not None and age>30000: raise ValueError(f"stale ticker: {age:.0f}ms")
        if len(candles)<60: raise ValueError("insufficient candle history")
        return {"venue":self.name,"symbol":symbol,"bid":bid,"ask":ask,"last":last,
                "timestamp_ms":ts,"age_ms":age,"book":book,"candles":candles,
                "market_limits":market.get("limits",{}),"precision":market.get("precision",{})}
