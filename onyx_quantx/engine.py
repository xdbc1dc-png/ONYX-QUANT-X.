"""Automatic market scanner and paper-only execution engine."""
import json
import math
import sqlite3
import sys
import time

import pandas as pd

from .config import CFG
from .exchanges import Venue
from .paper import PaperBroker
from .strategies import (
    breakout,
    ensemble,
    mean_reversion,
    momentum,
    multi_timeframe,
    orderbook_imbalance,
    volatility_expansion,
)

TIMEFRAMES = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}
COLUMNS = ["timestamp", "open", "high", "low", "close", "volume"]


def candle_frame(rows, timeframe):
    """Validate and return fresh, contiguous closed candles."""
    df = pd.DataFrame(rows, columns=COLUMNS)
    if df.empty:
        raise ValueError(f"No {timeframe} candles received")
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"Unsupported timeframe: {timeframe}")

    for column in COLUMNS:
        df[column] = pd.to_numeric(df[column], errors="coerce")
    if df[COLUMNS].isna().any().any() or not df[COLUMNS].apply(
        lambda column: column.map(lambda value: math.isfinite(float(value)))
    ).all().all():
        raise ValueError(f"Malformed {timeframe} candles")
    timestamps = df["timestamp"].astype(float)
    if timestamps.duplicated().any() or not timestamps.is_monotonic_increasing:
        raise ValueError(f"{timeframe} candle timestamps must be sorted and unique")
    prices = df[["open", "high", "low", "close"]]
    if (prices <= 0).any().any() or (df["volume"] < 0).any():
        raise ValueError(f"Invalid {timeframe} candle prices or volume")
    if (
        (df["high"] < prices[["open", "low", "close"]].max(axis=1)).any()
        or (df["low"] > prices[["open", "high", "close"]].min(axis=1)).any()
    ):
        raise ValueError(f"Invalid {timeframe} OHLC bounds")

    now_ms = time.time() * 1000
    duration = TIMEFRAMES[timeframe]
    df = df[timestamps.add(duration) <= now_ms].reset_index(drop=True)
    if len(df) < 80:
        raise ValueError(f"Insufficient completed {timeframe} candles: {len(df)}")
    closed_timestamps = df["timestamp"].astype(float)
    if (closed_timestamps.diff().dropna() != duration).any():
        raise ValueError(f"Missing or irregular {timeframe} candles")
    if now_ms - (float(closed_timestamps.iloc[-1]) + duration) > 3 * duration:
        raise ValueError(f"Stale {timeframe} candles")
    return df.reset_index(drop=True)


class PaperTradingEngine:
    def __init__(self, venue="bingx", symbols=None, broker=None):
        self.venue = Venue(venue)
        self.symbols = list(symbols or CFG.symbols)
        self.broker = broker or PaperBroker(
            db_path=CFG.db_path,
            starting_cash=CFG.starting_cash_usd
        )
        self.cooldown = CFG.cooldown_seconds
        self._last_entry = {}
        self._markets_loaded = False
        self._service_mode = False

    def _ensure_markets(self):
        if not self._markets_loaded:
            self.venue.markets()
            self._markets_loaded = True

    def _frames(self, symbol):
        snap = self.venue.snapshot(symbol, timeframe="1m", limit=150)
        frames = {"1m": candle_frame(snap["candles"], "1m")}
        for tf in ("5m", "15m", "1h"):
            rows = self.venue.client.fetch_ohlcv(symbol, tf, limit=150)
            frames[tf] = candle_frame(rows, tf)
        return snap, frames

    def _cooldown_active(self, symbol):
        if self.cooldown <= 0:
            return False

        now = time.time()
        try:
            with sqlite3.connect(self.broker.db_path, timeout=15) as db:
                rows = db.execute(
                    "SELECT timestamp, details FROM events "
                    "WHERE event='POSITION_OPENED' "
                    "ORDER BY timestamp DESC LIMIT 500"
                ).fetchall()

            for timestamp, details in rows:
                event = json.loads(details)
                if event.get("symbol") == symbol:
                    return now - float(timestamp) < self.cooldown

            return False
        except (sqlite3.Error, ValueError, TypeError, json.JSONDecodeError):
            # Fail closed: do not open a trade if cooldown status cannot be verified.
            return True

    def run_once(self):
        results = []
        marks = {}

        # First collect market data and manage any existing positions.
        market_data = {}
        try:
            available_symbols = set(self.venue.perpetual_symbols())
            if self.symbols:
                invalid_symbols = sorted(set(self.symbols) - available_symbols)
                if invalid_symbols:
                    results.append({
                        "mode": "PAPER",
                        "status": "UNSUPPORTED_SYMBOLS",
                        "symbols": invalid_symbols,
                        "reason": "Not active BingX linear USDT perpetual contracts",
                    })
                scan = [
                    {"symbol": symbol}
                    for symbol in self.symbols
                    if symbol in available_symbols
                ]
            else:
                scan = self.venue.scan_perpetuals()[:50]
            active_symbols = sorted({
                item["symbol"] for item in scan
            } | {
                position["symbol"]
                for position in self.broker.snapshot()["open_positions"]
            })
        except Exception as exc:
            active_symbols = [
                position["symbol"]
                for position in self.broker.snapshot()["open_positions"]
            ]
            results.append({
                "mode": "PAPER",
                "status": "UNIVERSE_SCAN_ERROR",
                "error": str(exc),
            })

        for symbol in active_symbols:
            try:
                if self._service_mode:
                    self.broker.heartbeat_engine()
                self._ensure_markets()
                snap, frames = self._frames(symbol)
                bid = float(snap["bid"])
                ask = float(snap["ask"])
                if bid <= 0 or ask <= 0 or ask < bid:
                    raise ValueError(f"Invalid market quote for {symbol}")
                marks[symbol] = {"bid": bid, "ask": ask}
                market_data[symbol] = (snap, frames)
            except Exception as exc:
                results.append({
                    "symbol": symbol, "mode": "PAPER",
                    "status": "DATA_ERROR", "error": str(exc)
                })

        if marks:
            try:
                self.broker.manage_positions(marks)
            except Exception as exc:
                results.append({
                    "mode": "PAPER", "status": "POSITION_MANAGER_ERROR",
                    "error": str(exc)
                })

        for symbol, (snap, frames) in market_data.items():
            try:
                parts = {
                    "momentum": momentum(frames["1m"]),
                    "mean_reversion": mean_reversion(frames["1m"]),
                    "breakout": breakout(frames["1m"]),
                    "volatility_expansion": volatility_expansion(frames["1m"]),
                    "orderbook": orderbook_imbalance(snap["book"]),
                    "multi_timeframe": multi_timeframe({
                        "5m": frames["5m"],
                        "15m": frames["15m"],
                        "1h": frames["1h"]
                    })
                }
                signal = ensemble(parts)
                execution = {
                    "opened": False,
                    "reason": "No qualifying paper signal"
                }

                service_running = (
                    not self._service_mode
                    or self.broker.operating_state()["desired_state"] == "RUNNING"
                )
                if signal.side in ("buy", "sell") and not service_running:
                    execution["reason"] = "New entries disabled by STOP request"
                elif signal.side in ("buy", "sell"):
                    if signal.stop_distance <= 0:
                        execution["reason"] = "Rejected: no valid positive stop distance"
                    elif self._cooldown_active(symbol):
                        execution["reason"] = "Rejected: entry cooldown active"
                    else:
                        entry_price = (
                            float(snap["ask"]) if signal.side == "buy"
                            else float(snap["bid"])
                        )
                        execution = self.broker.open_position(
                            symbol=symbol,
                            side=signal.side,
                            price=entry_price,
                            stop_distance=signal.stop_distance,
                            strategy="ensemble",
                            target_r=2.0,
                            require_running=self._service_mode,
                        )
                        if execution.get("opened"):
                            self._last_entry[symbol] = time.time()

                results.append({
                    "venue": self.venue.name,
                    "symbol": symbol,
                    "mode": "PAPER",
                    "bid": snap["bid"],
                    "ask": snap["ask"],
                    "spread_bps": (snap["ask"] / snap["bid"] - 1) * 10000,
                    "signal": signal.__dict__,
                    "strategies": {k: v.__dict__ for k, v in parts.items()},
                    "execution": execution,
                    "live_order_submitted": False
                })
            except Exception as exc:
                results.append({
                    "symbol": symbol, "mode": "PAPER",
                    "status": "SCAN_ERROR", "error": str(exc),
                    "live_order_submitted": False
                })

        return {
            "timestamp": time.time(),
            "mode": "PAPER",
            "currency": "USD",
            "account": self.broker.snapshot(),
            "results": results,
            "live_trading_enabled": False
        }

    def run_forever(self, interval=None):
        """Run as a persistent service, honoring durable dashboard state."""
        interval = float(interval or CFG.scan_interval)
        self._service_mode = True
        while True:
            state = self.broker.operating_state()
            if state["desired_state"] == "STOPPED":
                positions = self.broker.snapshot()["open_positions"]
                if positions:
                    self.broker.set_operating_status("STOPPING")
                    self.broker.record_engine_health("STOPPING")
                    self._close_positions_for_shutdown(positions)
                    positions = self.broker.snapshot()["open_positions"]
                if not positions:
                    self.broker.set_operating_status("STOPPED")
                    self.broker.record_engine_health("STOPPED")
                time.sleep(min(interval, 5) if positions else interval)
                continue

            try:
                self.broker.set_operating_status("RUNNING")
                self.broker.record_engine_health("RUNNING")
                report = self.run_once()
                self.broker.record_engine_health(
                    "RUNNING",
                    self._market_data_health(report),
                    scan_completed=True,
                )
                print(json.dumps(report, indent=2, default=str), flush=True)
            except Exception as exc:
                self.broker.set_operating_status("ERROR")
                self.broker.record_engine_health(
                    "ERROR", "UNAVAILABLE",
                    scan_completed=True,
                    error_type=type(exc).__name__,
                )
                print(json.dumps({
                    "mode": "PAPER",
                    "status": "ENGINE_ERROR",
                    "error": str(exc),
                }), file=sys.stderr, flush=True)
                time.sleep(min(interval, 5))
                continue
            time.sleep(interval)

    @staticmethod
    def _market_data_health(report):
        results = report.get("results", [])
        observed = any("signal" in result for result in results)
        failed = any(
            result.get("status") in {
                "UNIVERSE_SCAN_ERROR", "DATA_ERROR", "SCAN_ERROR"
            }
            for result in results
        )
        if observed and failed:
            return "DEGRADED"
        if observed:
            return "HEALTHY"
        if failed:
            return "UNAVAILABLE"
        return "NOT_OBSERVED"

    def _close_positions_for_shutdown(self, positions):
        """Flatten paper positions only when a fresh executable quote is available."""
        for position in positions:
            symbol = position["symbol"]
            try:
                self._ensure_markets()
                snapshot = self.venue.snapshot(symbol, timeframe="1m", limit=80)
                price = (
                    float(snapshot["bid"])
                    if position["side"] == "long"
                    else float(snapshot["ask"])
                )
                result = self.broker.close_position(
                    symbol, price, reason="operator_stop"
                )
                print(json.dumps({
                    "mode": "PAPER",
                    "event": "STOP_POSITION_CLOSE",
                    "symbol": symbol,
                    "result": result,
                }, default=str), flush=True)
            except Exception as exc:
                print(json.dumps({
                    "mode": "PAPER",
                    "event": "STOP_POSITION_CLOSE_RETRY",
                    "symbol": symbol,
                    "error": str(exc),
                }), file=sys.stderr, flush=True)


# Backwards-compatible name for existing imports.
ResearchEngine = PaperTradingEngine
