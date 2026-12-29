"""Automatic market scanner and paper-only execution engine."""
import json
import math
import os
import sqlite3
import sys
import threading
import time
import uuid
from decimal import Decimal

import pandas as pd

from .bingx_client import (
    BingXAPIError,
    BingXClient,
    BingXCredentialsMissing,
    BingXError,
)
from .bingx_stream import BingXStream
from .config import CFG
from .exchange_gateway import LiveExchangeGateway
from .exchange_state import ExchangeStateStore
from .exchanges import Venue
from .futures import ContractSpec, contract_quantity
from .paper import PaperBroker
from .risk import FuturesRiskLimits, size_futures_order, validate_futures_order
from .strategies import (
    breakout,
    ema_crossover,
    ensemble,
    macd_momentum,
    mean_reversion,
    momentum,
    multi_timeframe,
    orderbook_imbalance,
    rsi_momentum,
    support_resistance_retest,
    trend_following,
    volatility_expansion,
    vwap_reversion,
)

TIMEFRAMES = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}
COLUMNS = ["timestamp", "open", "high", "low", "close", "volume"]
def _order_rows(data):
    """Normalize BingX open-orders data to a list of order dicts.

    Production returns a bare list; the VST demo endpoint returns
    ``{"orders": [...]}``. Accept both, reject anything else.
    """
    if isinstance(data, dict):
        data = data.get("orders")
    if not isinstance(data, list) or any(
        not isinstance(row, dict) for row in data
    ):
        return None
    return data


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
                "error_type": type(exc).__name__,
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
                    "status": "DATA_ERROR", "error_type": type(exc).__name__
                })

        if marks:
            try:
                self.broker.manage_positions(marks)
            except Exception as exc:
                results.append({
                    "mode": "PAPER", "status": "POSITION_MANAGER_ERROR",
                    "error_type": type(exc).__name__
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
                    }),
                    "trend_following": trend_following({
                        "1m": frames["1m"],
                        "5m": frames["5m"],
                        "15m": frames["15m"],
                        "1h": frames["1h"],
                    }),
                    "ema_crossover": ema_crossover(frames["1m"]),
                    "rsi_momentum": rsi_momentum(frames["1m"]),
                    "macd_momentum": macd_momentum(frames["1m"]),
                    "vwap_reversion": vwap_reversion(frames["1m"]),
                    "support_resistance_retest": support_resistance_retest(frames["1m"]),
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
                    "status": "SCAN_ERROR", "error_type": type(exc).__name__,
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
        self.broker.disarm_on_engine_start()
        while True:
            state = self.broker.operating_state()
            if state["desired_state"] == "STOPPED":
                positions = []
                if state["status"] == "STOPPING":
                    positions = self.broker.snapshot()["open_positions"]
                if positions:
                    self.broker.record_engine_health("STOPPING")
                    self._close_positions_for_shutdown(positions)
                    positions = self.broker.snapshot()["open_positions"]
                if state["status"] == "STOPPING" and not positions:
                    self.broker.complete_stop_if_flat()
                if not positions:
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
                    "error_type": type(exc).__name__,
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
                    "error_type": type(exc).__name__,
                }), file=sys.stderr, flush=True)


class LiveTradingEngine:
    """Fail-closed BingX live or demo engine."""

    def __init__(self, venue="bingx", symbols=None):
        CFG.validate()
        if CFG.mode not in {"LIVE", "DEMO"}:
            raise RuntimeError("LiveTradingEngine requires TRADING_MODE=LIVE or DEMO")
        self.state = ExchangeStateStore(CFG.db_path)
        self.state.stop_on_engine_start()
        if not CFG.live_credentials_configured:
            raise BingXCredentialsMissing(
                f"{CFG.mode} CONFIGURED — AUTHENTICATION BLOCKED: "
                "BINGX_API_KEY and BINGX_API_SECRET are required"
            )
        self.symbols = list(symbols or CFG.symbols)
        self.client = BingXClient()
        self.gateway = LiveExchangeGateway(
            enabled=True,
            client=self.client,
        )
        self.environment = "DEMO_VST" if CFG.mode == "DEMO" else "PRODUCTION"
        self.currency = "VST" if CFG.mode == "DEMO" else "USDT"
        self.venue = Venue(venue)
        self.stream = BingXStream(self.client, self.state)
        self.ready = False
        self._markets_loaded = False

    def reconcile(self):
        """Authenticate and reconcile all authoritative BingX state."""
        server_time = self.client.sync_time()
        balance_payload = self.client.account_balance(currency=getattr(self,"currency","USDT"))
        positions_payload = self.client.positions(currency=getattr(self,"currency","USDT"))
        orders_payload = self.client.open_orders(currency=getattr(self,"currency","USDT"))
        contracts_payload = self.client.contracts()
        mode_payload = self.client.position_mode()

        balance_data = balance_payload.get("data")
        position_data = positions_payload.get("data")
        order_data = _order_rows(orders_payload.get("data"))
        contract_data = contracts_payload.get("data")
        if not isinstance(balance_data, list):
            raise RuntimeError("BingX account balance response is unavailable")
        matches = [
            item for item in balance_data
            if isinstance(item, dict) and item.get("asset") == getattr(self,"currency","USDT")
        ]
        if len(matches) != 1:
            currency = getattr(self, "currency", "USDT")
            raise RuntimeError(
                f"BingX {currency} account balance is unavailable"
            )
        balance_data = matches[0]
        if not isinstance(position_data, list):
            raise RuntimeError("BingX positions response is unavailable")
        if not isinstance(order_data, list):
            raise RuntimeError("BingX open-orders response is unavailable")
        if not isinstance(contract_data, list):
            raise RuntimeError("BingX contract metadata is unavailable")

        aliases = {
            "asset": balance_data.get("asset", getattr(self,"currency","USDT")),
            "balance": balance_data.get("balance"),
            "equity": balance_data.get("equity"),
            "availableMargin": balance_data.get("availableMargin"),
            "usedMargin": balance_data.get("usedMargin"),
            "frozenMargin": balance_data.get("frozenMargin", 0),
            "unrealizedProfit": balance_data.get("unrealizedProfit", 0),
            "realizedProfit": balance_data.get("realizedProfit", 0),
            "shortUid": balance_data.get("shortUid"),
        }
        if any(aliases[name] is None for name in (
            "balance", "equity", "availableMargin", "usedMargin"
        )):
            raise RuntimeError("BingX balance response lacks required account fields")
        account = self.state.save_account_snapshot(aliases)
        self.state.reconcile_positions(position_data)
        self.state.reconcile_open_orders(order_data)
        self.state.invalidate_protection_orders()
        for order in order_data:
            order_type = str(order.get("type", "")).upper()
            if order_type in {"STOP_MARKET", "STOP"}:
                protection_type = "STOP_LOSS"
            elif order_type in {"TAKE_PROFIT_MARKET", "TAKE_PROFIT"}:
                protection_type = "TAKE_PROFIT"
            else:
                continue
            protection_status = str(order.get("status", "")).upper()
            self.state.save_protection_order(
                order.get("orderID", order.get("orderId")),
                protection_type,
                str(order.get("symbol")),
                str(order.get("side", "")).upper(),
                Decimal(str(order.get("origQty", "0"))),
                Decimal(str(order.get("stopPrice", order.get("price", "0")))),
                status=protection_status or "UNKNOWN",
                client_order_id=order.get("clientOrderId"),
                verified=False,
                raw_response=order,
            )
        income_payload = self.client.income(limit=100)
        income_data = income_payload.get("data")
        if isinstance(income_data, list):
            self.state.record_income(income_data)
            fees = sum(
                (
                    Decimal(str(item["income"]))
                    for item in income_data
                    if str(item.get("incomeType")).upper() == "TRADING_FEE"
                ),
                Decimal(0),
            )
            funding = sum(
                (
                    Decimal(str(item["income"]))
                    for item in income_data
                    if str(item.get("incomeType")).upper() == "FUNDING_FEE"
                ),
                Decimal(0),
            )
        else:
            fees = Decimal(0)
            funding = Decimal(0)
        try:
            fills_payload = self.client.fill_history(limit=100)
            fills_data = fills_payload.get("data")
            if isinstance(fills_data, list):
                self.state.record_fill_history(fills_data)
        except BingXAPIError:
            self.state.record_audit_event(
                "FILL_HISTORY_UNAVAILABLE",
                details={"exchange": "BingX"},
            )
        gross_exposure = sum(
            (
                abs(
                    Decimal(str(position["positionAmt"]))
                    * Decimal(str(position.get(
                        "markPrice", position.get("avgPrice", 0)
                    )))
                )
                for position in position_data
                if isinstance(position, dict)
            ),
            Decimal(0),
        )
        try:
            self.state.record_performance_snapshot(
                equity=Decimal(str(aliases["equity"])),
                available_margin=Decimal(str(aliases["availableMargin"])),
                realised_pnl=Decimal(str(aliases["realizedProfit"])),
                unrealised_pnl=Decimal(str(aliases["unrealizedProfit"])),
                fees=fees,
                funding=funding,
                gross_exposure=gross_exposure,
            )
        except (ArithmeticError, KeyError, TypeError, ValueError):
            raise RuntimeError("Live performance snapshot could not be verified")

        active_symbols = []
        for contract in contract_data:
            symbol = contract.get("symbol")
            if (
                isinstance(symbol, str)
                and symbol.endswith("-USDT")
                and contract.get("status") not in {"OFFLINE", "DELISTED"}
            ):
                active_symbols.append(symbol)
        if not active_symbols:
            raise RuntimeError("No active BingX USDT-M contracts are available")

        for position in position_data:
            try:
                quantity = Decimal(str(position["positionAmt"]))
                if not quantity.is_finite():
                    raise ValueError
                if quantity == 0:
                    continue
            except (KeyError, ValueError, TypeError, ArithmeticError):
                self.state.set_emergency_halt(
                    True,
                    "Position quantity unavailable during protection reconciliation",
                )
                raise RuntimeError("Position quantity unavailable")
            valid_protections = self._verified_protection_orders(
                position, order_data,
            )
            types = {item["protection_type"] for item in valid_protections}
            if types != {"STOP_LOSS", "TAKE_PROFIT"}:
                symbol = str(position.get("symbol", "unknown"))
                try:
                    adjusted = self._adjust_protection_for_position(
                        position, order_data,
                    )
                except Exception as exc:
                    self.state.set_emergency_halt(
                        True,
                        f"Protection adjustment failed for {symbol}",
                    )
                    self.state.record_engine_health(
                        "HALTED",
                        exchange=getattr(self, "environment", "PRODUCTION"),
                        market_data="UNAVAILABLE",
                        reconciled=True,
                        error_type=type(exc).__name__,
                    )
                    raise RuntimeError(
                        f"Protection reconciliation failed for {symbol}"
                    ) from exc
                if not adjusted:
                    self.state.set_emergency_halt(
                        True,
                        f"Missing or unverified protection for {symbol}",
                    )
                    raise RuntimeError(
                        f"Protection reconciliation failed for {symbol}"
                    )
                valid_protections = adjusted
            for item in valid_protections:
                self.state.save_protection_order(
                    item["exchange_order_id"],
                    item["protection_type"],
                    item["symbol"],
                    item["side"],
                    item["quantity"],
                    item["trigger_price"],
                    status=item["status"],
                    client_order_id=item["client_order_id"],
                    verified=True,
                    raw_response=item["raw_response"],
                )

        market_health = "UNAVAILABLE"
        try:
            ticker_payload = self.client.ticker()
            ticker_data = ticker_payload.get("data")
            if isinstance(ticker_data, list) and ticker_data:
                fresh_quotes = []
                now_ms = time.time() * 1000
                for ticker in ticker_data:
                    if not isinstance(ticker, dict):
                        continue
                    bid = ticker.get("bidPrice") or ticker.get("bid")
                    ask = ticker.get("askPrice") or ticker.get("ask")
                    timestamp = ticker.get("time")
                    if bid is None or ask is None:
                        continue
                    bid, ask = float(bid), float(ask)
                    if bid <= 0 or ask < bid:
                        continue
                    if timestamp is not None:
                        age = now_ms - float(timestamp)
                        if age < -5000 or age > 30000:
                            continue
                    fresh_quotes.append((bid, ask))
                if fresh_quotes:
                    market_health = "HEALTHY"
            elif isinstance(ticker_data, dict):
                bid = ticker_data.get("bidPrice") or ticker_data.get("bid")
                ask = ticker_data.get("askPrice") or ticker_data.get("ask")
                if bid is not None and ask is not None:
                    bid, ask = float(bid), float(ask)
                    if bid > 0 and ask >= bid:
                        market_health = "HEALTHY"
        except (BingXAPIError, TypeError, ValueError):
            market_health = "UNAVAILABLE"

        if market_health != "HEALTHY":
            self.ready = False
            self.state.record_engine_health(
                "ERROR",
                exchange=getattr(self,"environment","PRODUCTION"),
                market_data="UNAVAILABLE",
                reconciled=True,
                error_type="MARKET_DATA_UNAVAILABLE",
            )
            control = self.state.operating_state()
            if control["status"] != "STOPPING":
                self.state.set_operating_status("ERROR")
            raise RuntimeError("READY rejected: verified market data is unavailable")

        self.ready = True
        control = self.state.operating_state()
        if control["emergency_halt"]:
            operating_status = "HALTED"
        elif control["desired_state"] == "RUNNING":
            operating_status = "READY"
        elif control["status"] == "STOPPING":
            operating_status = "STOPPING"
        else:
            operating_status = "STOPPED"
        self.state.record_engine_health(
            operating_status,
            exchange=getattr(self,"environment","PRODUCTION"),
            market_data=market_health,
            reconciled=True,
            scan_completed=True,
        )
        self.state.set_operating_status(operating_status)
        return {
            "server_time_ms": server_time,
            "account": account,
            "positions": position_data,
            "open_orders": order_data,
            "contracts": len(contract_data),
            "active_contracts": len(active_symbols),
            "position_mode": mode_payload.get("data"),
        }

    def _adjust_protection_for_position(self, position, order_data):
        quantity = Decimal(str(position["positionAmt"]))
        if not quantity.is_finite() or quantity == 0:
            return []
        absolute_quantity = abs(quantity)
        symbol = str(position["symbol"])
        position_side = str(position["positionSide"]).upper()
        one_way_mode = position_side == "BOTH"
        if position_side == "BOTH":
            position_side = "LONG" if quantity > 0 else "SHORT"
        if position_side not in {"LONG", "SHORT"}:
            return False

        exact = self._verified_protection_orders(position, order_data)
        exact_types = {item["protection_type"] for item in exact}
        protection_types = {
            "STOP_MARKET": "STOP_LOSS",
            "STOP": "STOP_LOSS",
            "TAKE_PROFIT_MARKET": "TAKE_PROFIT",
            "TAKE_PROFIT": "TAKE_PROFIT",
        }
        for order in order_data:
            if not isinstance(order, dict) or order.get("symbol") != symbol:
                continue
            order_type = protection_types.get(str(order.get("type", "")).upper())
            if order_type is None:
                continue
            try:
                order_quantity = Decimal(str(order["origQty"]))
            except (KeyError, TypeError, ValueError, ArithmeticError):
                order_quantity = Decimal(-1)
            if order_quantity != absolute_quantity:
                order_id = order.get("orderID", order.get("orderId"))
                if order_id in (None, ""):
                    return False
                result = self.gateway.cancel_order(order_id, symbol)
                if result.get("state") not in {"CANCELLED", "CANCELED"}:
                    return False

        entry = Decimal(str(position["avgPrice"]))
        intent = self.state.latest_order_intent(symbol, position_side)
        if intent:
            stop_price = Decimal(str(intent["stop_price"]))
            take_profit = Decimal(str(intent["take_profit_price"]))
        else:
            stop_price = (
                entry * Decimal("0.98")
                if position_side == "LONG"
                else entry * Decimal("1.02")
            )
            take_profit = (
                entry * Decimal("1.04")
                if position_side == "LONG"
                else entry * Decimal("0.96")
            )
        close_side = "SELL" if position_side == "LONG" else "BUY"
        new_items = []
        requested = []
        if "STOP_LOSS" not in exact_types:
            requested.append(("STOP_LOSS", "STOP_MARKET", stop_price))
        if "TAKE_PROFIT" not in exact_types:
            requested.append(("TAKE_PROFIT", "TAKE_PROFIT_MARKET", take_profit))

        for protection_type, order_type, trigger in requested:
            client_order_id = f"onyx-protection-{uuid.uuid4().hex}"
            submit_params = {
                "symbol": symbol,
                "order_type": order_type,
                "side": close_side,
                "quantity": absolute_quantity,
                "stop_price": trigger,
                "position_side": "BOTH" if one_way_mode else position_side,
                "client_order_id": client_order_id,
            }
            if one_way_mode:
                submit_params["reduce_only"] = True
            result = self.gateway.submit_order(**submit_params)
            order_id = result.get("orderId")
            if result.get("state") != "ACKNOWLEDGED" or order_id in (None, ""):
                return False
            status = self.gateway.fetch_order(order_id, symbol)
            if status.get("state") != "ACKNOWLEDGED":
                return False
            item = {
                "exchange_order_id": str(order_id),
                "protection_type": protection_type,
                "symbol": symbol,
                "side": close_side,
                "quantity": absolute_quantity,
                "trigger_price": trigger,
                "status": "ACKNOWLEDGED",
                "client_order_id": client_order_id,
                "raw_response": status,
            }
            self.state.save_protection_order(
                item["exchange_order_id"],
                item["protection_type"],
                item["symbol"],
                item["side"],
                item["quantity"],
                item["trigger_price"],
                status=item["status"],
                client_order_id=item["client_order_id"],
                verified=True,
                raw_response=item["raw_response"],
            )
            new_items.append(item)
        return exact + new_items

    def monitor_positions(self):
        snapshot = self.state.live_snapshot()
        account = snapshot["account"]
        if account is None:
            raise RuntimeError("live account snapshot is unavailable")
        monitored = []
        for position in snapshot["positions"]:
            try:
                quantity = Decimal(str(position["quantity"]))
                mark = Decimal(str(
                    position["mark_price"] or position["entry_price"]
                ))
                entry = Decimal(str(position["entry_price"]))
                initial_margin = Decimal(str(position["initial_margin"]))
            except (ArithmeticError, KeyError, TypeError, ValueError):
                raise RuntimeError("live position monitoring data is invalid")
            if not quantity or not quantity.is_finite() or not mark.is_finite():
                continue
            absolute_quantity = abs(quantity)
            protections = [
                item for item in snapshot["protections"]
                if item["symbol"] == position["symbol"]
                and item["verified"] == 1
                and Decimal(str(item["quantity"])) == absolute_quantity
            ]
            protection_types = {
                item["protection_type"] for item in protections
            }
            if protection_types != {"STOP_LOSS", "TAKE_PROFIT"}:
                self.state.set_emergency_halt(
                    True,
                    f"Live protection mismatch for {position['symbol']}",
                )
                raise RuntimeError("Live protection mismatch")
            monitored.append({
                "symbol": position["symbol"],
                "position_side": position["position_side"],
                "quantity": str(absolute_quantity),
                "entry_price": str(entry),
                "mark_price": str(mark),
                "initial_margin": str(initial_margin),
                "unrealised_pnl": str(position["unrealized_pnl"]),
                "stop_loss": next(
                    item["trigger_price"] for item in protections
                    if item["protection_type"] == "STOP_LOSS"
                ),
                "take_profit": next(
                    item["trigger_price"] for item in protections
                    if item["protection_type"] == "TAKE_PROFIT"
                ),
            })
        return {
            "equity": str(account["equity"]),
            "available_margin": str(account["available_margin"]),
            "realised_pnl": str(account["realized_pnl"]),
            "unrealised_pnl": str(account["unrealized_pnl"]),
            "positions": monitored,
        }

    @staticmethod
    def _verified_protection_orders(position, orders):
        try:
            quantity = Decimal(str(position["positionAmt"]))
            if not quantity.is_finite() or not quantity:
                return []
            symbol = str(position["symbol"])
            position_side = str(position["positionSide"]).upper()
            if position_side == "BOTH":
                if quantity == 0:
                    return []
                position_side = "LONG" if quantity > 0 else "SHORT"
            if position_side not in {"LONG", "SHORT"}:
                return []
            expected_side = "SELL" if position_side == "LONG" else "BUY"
            entry_price = Decimal(str(position["avgPrice"]))
            if not entry_price.is_finite() or entry_price <= 0:
                return []
            expected_quantity = abs(quantity)
        except (KeyError, ValueError, TypeError, ArithmeticError):
            return []

        type_map = {
            "STOP_MARKET": ("STOP_LOSS", "stopPrice"),
            "STOP": ("STOP_LOSS", "stopPrice"),
            "TAKE_PROFIT_MARKET": ("TAKE_PROFIT", "stopPrice"),
            "TAKE_PROFIT": ("TAKE_PROFIT", "stopPrice"),
        }
        valid = []
        for order in orders:
            if not isinstance(order, dict) or order.get("symbol") != symbol:
                continue
            mapped = type_map.get(str(order.get("type", "")).upper())
            if mapped is None:
                continue
            protection_type, trigger_key = mapped
            if (
                str(order.get("status", "")).upper() not in {"NEW", "PENDING"}
                or str(order.get("positionSide", "")).upper()
                    not in {position_side, "BOTH"}
                or str(order.get("side", "")).upper() != expected_side
            ):
                continue
            if (
                str(order.get("positionSide", "")).upper() == "BOTH"
                and order.get("reduceOnly") not in (True, "true", "TRUE")
            ):
                continue
            try:
                order_quantity = Decimal(str(order["origQty"]))
                executed_quantity = Decimal(str(order.get("executedQty", "0")))
                trigger_price = Decimal(str(order[trigger_key]))
                if (
                    not order_quantity.is_finite()
                    or not executed_quantity.is_finite()
                    or not trigger_price.is_finite()
                    or order_quantity != expected_quantity
                    or executed_quantity != 0
                    or trigger_price <= 0
                ):
                    continue
                if protection_type == "STOP_LOSS":
                    valid_direction = (
                        trigger_price < entry_price
                        if position_side == "LONG"
                        else trigger_price > entry_price
                    )
                else:
                    valid_direction = (
                        trigger_price > entry_price
                        if position_side == "LONG"
                        else trigger_price < entry_price
                    )
                order_id = order.get("orderID", order.get("orderId"))
                if not valid_direction or order_id in (None, ""):
                    continue
            except (KeyError, ValueError, TypeError, ArithmeticError):
                continue
            valid.append({
                "exchange_order_id": str(order_id),
                "protection_type": protection_type,
                "symbol": symbol,
                "side": expected_side,
                "quantity": expected_quantity,
                "trigger_price": trigger_price,
                "status": str(order["status"]).upper(),
                "client_order_id": order.get("clientOrderId"),
                "raw_response": order,
            })
        types = [item["protection_type"] for item in valid]
        if types.count("STOP_LOSS") != 1 or types.count("TAKE_PROFIT") != 1:
            return []
        return valid

    def run_once(self):
        if not self.ready:
            reconciliation = self.reconcile()
        else:
            reconciliation = None

        control = self.state.operating_state()
        if control["desired_state"] != "RUNNING":
            return {
                "timestamp": time.time(),
                "mode": CFG.mode,
                "status": "STOPPED",
                "reconciliation": reconciliation,
                "live_trading_enabled": CFG.live_trading_enabled,
            }

        emergency = control["emergency_halt"]
        if emergency:
            return {
                "timestamp": time.time(),
                "mode": CFG.mode,
                "status": "HALTED",
                "reason": control["halt_reason"],
                "live_trading_enabled": CFG.live_trading_enabled,
            }

        try:
            reconciliation = self.reconcile()
        except Exception as exc:
            self.state.record_engine_health(
                "ERROR",
                exchange=getattr(self,"environment","PRODUCTION"),
                market_data="UNAVAILABLE",
                error_type=type(exc).__name__,
            )
            return {
                "timestamp": time.time(),
                "mode": CFG.mode,
                "status": "RECONCILIATION_ERROR",
                "error_type": type(exc).__name__,
                "live_trading_enabled": CFG.live_trading_enabled,
            }

        # DEMO verification is durable and fail-closed. LIVE has no supported
        # lifecycle verifier and therefore remains permanently disabled here.
        entry_verified = (
            CFG.mode == "DEMO"
            and self.state.demo_lifecycle_verified() is True
        )
        if not entry_verified:
            self.state.set_emergency_halt(
                True,
                (
                    "Demo entry disabled: risk and protection lifecycle not verified"
                    if CFG.mode == "DEMO"
                    else "Live entry disabled: risk and protection lifecycle not verified"
                ),
            )
            self.state.record_engine_health(
                "HALTED",
                exchange=getattr(self,"environment","PRODUCTION"),
                market_data="UNAVAILABLE",
                error_type=f"{CFG.mode}_ENTRY_UNVERIFIED",
            )
            return {
                "timestamp": time.time(),
                "mode": CFG.mode,
                "status": "HALTED",
                "reason": (
                    "Demo entry disabled: risk and protection lifecycle not verified"
                    if CFG.mode == "DEMO"
                    else "Live entry disabled: risk and protection lifecycle not verified"
                ),
                "live_trading_enabled": False,
            }

        try:
            position_monitor = self.monitor_positions()
        except Exception as exc:
            return {
                "timestamp": time.time(),
                "mode": getattr(CFG, "mode", "LIVE"),
                "status": "HALTED",
                "reason": "Position monitoring failed",
                "error_type": type(exc).__name__,
                "live_trading_enabled": CFG.live_trading_enabled,
            }

        snapshot = self.state.live_snapshot()
        account = snapshot["account"]
        if account is None:
            raise RuntimeError("live account snapshot is unavailable")
        account_age = time.time() - float(account["sampled_at"])
        if account_age > 30:
            self.state.record_engine_health(
                "HALTED",
                exchange=getattr(self,"environment","PRODUCTION"),
                market_data="UNAVAILABLE",
                reconciled=False,
                error_type="STALE_ACCOUNT_SNAPSHOT",
            )
            self.state.set_emergency_halt(
                True,
                "Live account snapshot is stale",
            )
            raise RuntimeError("Live account snapshot is stale")
        equity = Decimal(str(account["equity"]))
        available_margin = Decimal(str(account["available_margin"]))

        results = []
        active_symbols = self.symbols or [
            item["symbol"]
            for item in snapshot["positions"]
            if item["symbol"]
        ]
        if not active_symbols:
            try:
                scan = self.venue.scan_perpetuals(
                    min_quote_volume=1_000_000,
                    max_spread_bps=20,
                )
                active_symbols = [item["symbol"] for item in scan[:50]]
            except Exception as exc:
                return {
                    "timestamp": time.time(),
                    "mode": CFG.mode,
                    "status": "MARKET_SCAN_ERROR",
                    "error_type": type(exc).__name__,
                    "live_order_submitted": False,
                }

        current_exposure = sum(
            (
                abs(
                    Decimal(str(position["quantity"]))
                    * Decimal(str(
                        position["mark_price"] or position["entry_price"]
                    ))
                )
                for position in snapshot["positions"]
            ),
            Decimal(0),
        )
        reserved_margin = sum(
            (
                Decimal(str(position["initial_margin"]))
                for position in snapshot["positions"]
            ),
            Decimal(0),
        )
        for symbol in active_symbols:
            try:
                market_symbol = symbol.replace("-USDT", "/USDT")
                snap, frames = self._live_frames(market_symbol)
                parts = {
                    "momentum": momentum(frames["1m"]),
                    "mean_reversion": mean_reversion(frames["1m"]),
                    "breakout": breakout(frames["1m"]),
                    "volatility_expansion": volatility_expansion(frames["1m"]),
                    "orderbook": orderbook_imbalance(snap["book"]),
                    "multi_timeframe": multi_timeframe({
                        "5m": frames["5m"],
                        "15m": frames["15m"],
                        "1h": frames["1h"],
                    }),
                    "trend_following": trend_following({
                        "1m": frames["1m"],
                        "5m": frames["5m"],
                        "15m": frames["15m"],
                        "1h": frames["1h"],
                    }),
                    "ema_crossover": ema_crossover(frames["1m"]),
                    "rsi_momentum": rsi_momentum(frames["1m"]),
                    "macd_momentum": macd_momentum(frames["1m"]),
                    "vwap_reversion": vwap_reversion(frames["1m"]),
                    "support_resistance_retest": support_resistance_retest(frames["1m"]),
                }
                signal = ensemble(parts)
                execution = {"opened": False, "reason": "No qualifying live signal"}
                if signal.side in {"buy", "sell"}:
                    try:
                        execution = self._submit_live_signal(
                            symbol,
                            market_symbol,
                            snap,
                            signal,
                            equity,
                            available_margin,
                            current_exposure,
                            reserved_margin,
                        )
                    except Exception as exc:
                        self.state.set_emergency_halt(
                            True, f"Entry execution outcome unknown: {type(exc).__name__}",
                        )
                        self.state.record_engine_health(
                            "HALTED", exchange=getattr(self, "environment", "PRODUCTION"),
                            market_data="UNAVAILABLE", error_type=type(exc).__name__,
                        )
                        return {
                            "timestamp": time.time(),
                            "mode": CFG.mode,
                            "status": "HALTED",
                            "reason": "Entry execution outcome requires reconciliation",
                            "results": results,
                            "live_trading_enabled": CFG.live_trading_enabled,
                        }
                    if execution.get("opened"):
                        current_exposure += Decimal(str(execution["notional"]))
                results.append({
                    "venue": "bingx",
                    "symbol": symbol,
                    "mode": CFG.mode,
                    "bid": snap["bid"],
                    "ask": snap["ask"],
                    "signal": signal.__dict__,
                    "strategies": {key: value.__dict__ for key, value in parts.items()},
                    "execution": execution,
                    "live_order_submitted": (
                        CFG.mode == "LIVE" and execution.get("opened", False)
                    ),
                    "demo_order_submitted": (
                        CFG.mode == "DEMO" and execution.get("opened", False)
                    ),
                })
                if execution.get("halted"):
                    return {
                        "timestamp": time.time(),
                        "mode": CFG.mode,
                        "status": "HALTED",
                        "reason": execution.get("reason"),
                        "results": results,
                        "live_trading_enabled": CFG.live_trading_enabled,
                    }
                if execution.get("opened"):
                    break
            except Exception as exc:
                results.append({
                    "symbol": symbol,
                    "mode": CFG.mode,
                    "status": "SCAN_ERROR",
                    "error_type": type(exc).__name__,
                    "live_order_submitted": False,
                })

        self.state.record_engine_health(
            "RUNNING",
            exchange=getattr(self,"environment","PRODUCTION"),
            market_data="HEALTHY",
            reconciled=True,
            scan_completed=True,
        )
        return {
            "timestamp": time.time(),
            "mode": CFG.mode,
            "currency": self.currency,
            "account": snapshot["account"],
            "position_monitor": position_monitor,
            "results": results,
            "live_trading_enabled": CFG.live_trading_enabled,
        }

    def _live_frames(self, symbol):
        snap = self.venue.snapshot(symbol, timeframe="1m", limit=150)
        frames = {"1m": candle_frame(snap["candles"], "1m")}
        for timeframe in ("5m", "15m", "1h"):
            rows = self.venue.client.fetch_ohlcv(
                symbol, timeframe, limit=150
            )
            frames[timeframe] = candle_frame(rows, timeframe)
        return snap, frames

    @staticmethod
    def _filled_quantity(status):
        response = status.get("response")
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, dict):
            data = response if isinstance(response, dict) else {}
        for key in ("executedQty", "executedQuantity", "executed", "cumQty"):
            if data.get(key) not in (None, ""):
                try:
                    quantity = Decimal(str(data[key]))
                    if quantity.is_finite() and quantity >= 0:
                        return quantity
                except (ArithmeticError, TypeError, ValueError):
                    return None
                return None
        return None

    def _finalize_entry_order(self, client_order_id, exchange_order_id, symbol):
        if exchange_order_id in (None, ""):
            return {"verified": False, "reason": "exchange order ID unavailable"}
        try:
            status = self.gateway.fetch_order(exchange_order_id, symbol)
        except Exception as exc:
            status = {"state": "UNKNOWN", "error_type": type(exc).__name__}
        if not isinstance(status, dict):
            status = {"state": "UNKNOWN"}

        terminal = {"FILLED", "CANCELLED", "REJECTED", "EXPIRED"}
        if status.get("state") not in terminal:
            self.state.transition(client_order_id, "CANCEL_REQUESTED")
            try:
                self.gateway.cancel_order(exchange_order_id, symbol)
                status = self.gateway.fetch_order(exchange_order_id, symbol)
            except Exception as exc:
                status = {"state": "UNKNOWN", "error_type": type(exc).__name__}
            if not isinstance(status, dict):
                status = {"state": "UNKNOWN"}

        final_state = status.get("state")
        if final_state not in terminal:
            return {
                "verified": False,
                "reason": "entry order terminal state could not be confirmed",
            }
        self.state.transition(
            client_order_id,
            final_state,
            exchange_order_id=exchange_order_id,
            raw_response=status,
        )
        filled_quantity = self._filled_quantity(status)
        if filled_quantity is None:
            return {
                "verified": False,
                "reason": "final executed quantity could not be confirmed",
                "state": final_state,
            }
        return {
            "verified": True,
            "state": final_state,
            "filled_quantity": filled_quantity,
        }

    def _submit_live_signal(
        self, bingx_symbol, ccxt_symbol, snap, signal,
        equity, available_margin, current_exposure, reserved_margin,
    ):
        signal_id = f"signal-{uuid.uuid4().hex}"
        signal_stop = Decimal(str(signal.stop_distance))
        self.state.record_strategy_signal(
            signal_id,
            bingx_symbol,
            "ensemble",
            signal.side,
            score=Decimal(str(signal.score)),
            stop_distance=signal_stop,
            details={"reason": signal.reason},
        )
        snapshot = self.state.live_snapshot()
        if CFG.mode == "DEMO" and len(snapshot["positions"]) >= 3:
            return {"opened": False, "reason": "maximum open positions reached"}
        if any(
            position["symbol"] == bingx_symbol
            for position in snapshot["positions"]
        ):
            return {"opened": False, "reason": "Existing position blocks duplicate entry"}
        if any(
            order["symbol"] == bingx_symbol
            for order in snapshot["open_orders"]
        ):
            return {"opened": False, "reason": "Outstanding BingX order blocks duplicate entry"}
        market = self.venue.markets().get(ccxt_symbol)
        if not isinstance(market, dict):
            return {"opened": False, "reason": "Contract metadata unavailable"}
        precision = market.get("precision") or {}
        limits = market.get("limits") or {}
        try:
            quantity_step = Decimal(str(precision.get("amount") or 0))
            price_step = Decimal(str(precision.get("price") or 0))
            minimum_quantity = Decimal(
                str((limits.get("amount") or {}).get("min") or 0)
            )
            minimum_notional = Decimal(
                str((limits.get("cost") or {}).get("min") or 5)
            )
        except Exception:
            return {"opened": False, "reason": "Invalid contract precision"}
        if quantity_step <= 0 or price_step <= 0:
            return {"opened": False, "reason": "Invalid contract precision"}

        entry = Decimal(str(
            snap["ask"] if signal.side == "buy" else snap["bid"]
        ))
        position_side = "LONG" if signal.side == "buy" else "SHORT"
        side = "BUY" if signal.side == "buy" else "SELL"
        try:
            self.gateway.set_margin_mode(
                bingx_symbol,
                CFG.live_margin_mode.lower(),
                )
            self.gateway.set_leverage(
                bingx_symbol,
                CFG.live_leverage,
                side=position_side,
            )
            leverage_payload = self.client.leverage(bingx_symbol)
            leverage_data = leverage_payload.get("data")
            if not isinstance(leverage_data, dict):
                return {"opened": False, "reason": "Leverage readback unavailable"}
            raw_leverage = leverage_data.get(
                "longLeverage" if position_side == "LONG" else "shortLeverage"
            )
            leverage = Decimal(str(raw_leverage))
            if not leverage.is_finite() or leverage <= 0:
                return {"opened": False, "reason": "Verified leverage unavailable"}
            if leverage != Decimal(str(CFG.live_leverage)):
                return {"opened": False, "reason": "Exchange leverage readback mismatch"}
        except (BingXAPIError, BingXError, ValueError, RuntimeError):
            return {"opened": False, "reason": "Leverage or margin verification failed"}

        sized = size_futures_order(
            equity=equity,
            available_margin=available_margin,
            reserved_margin=reserved_margin,
            price=entry,
            stop_distance=signal_stop,
            leverage=leverage,
            current_exposure=current_exposure,
            quantity_step=quantity_step,
            minimum_quantity=minimum_quantity,
            minimum_notional=minimum_notional,
        )
        if not sized["allowed"]:
            self.state.record_risk_decision(
                f"risk-{uuid.uuid4().hex}",
                bingx_symbol,
                False,
                sized["reason"],
                equity=equity,
                available_margin=available_margin,
                reserved_margin=reserved_margin,
                proposed_notional=0,
                required_margin=0,
                details={"stage": "position_sizing"},
            )
            return {"opened": False, "reason": sized["reason"]}

        try:
            references = self.state.risk_reference_equity()
            spread_bps = (
                (Decimal(str(snap["ask"])) / Decimal(str(snap["bid"])) - 1)
                * Decimal(10000)
            )
            liquidity = Decimal(str(snap.get("quote_volume") or 0))
            data_age = max(
                Decimal(0),
                (Decimal(str(time.time() * 1000)) - Decimal(str(snap["timestamp_ms"])))
                / Decimal(1000),
            )
            correlated_exposure = sum(
                (
                    abs(
                        Decimal(str(position["quantity"]))
                        * Decimal(str(
                            position["mark_price"] or position["entry_price"]
                        ))
                    )
                    for position in snapshot["positions"]
                    if position["position_side"] == position_side
                ),
                Decimal(0),
            )
            open_position_count = len(snapshot["positions"])
            approved = validate_futures_order(
                equity=equity,
                available_margin=available_margin,
                reserved_margin=reserved_margin,
                proposed_notional=sized["notional"],
                leverage=leverage,
                spread_bps=spread_bps,
                liquidity_usd=liquidity,
                data_age_seconds=data_age,
                exchange_connected=True,
                open_position_count=open_position_count,
                current_exposure=current_exposure,
                correlated_exposure=correlated_exposure,
                day_start_equity=references["day_start_equity"],
                peak_equity=references["peak_equity"],
                limits=(
                    FuturesRiskLimits(max_open_positions=3)
                    if CFG.mode == "DEMO" else FuturesRiskLimits()
                ),
            )
        except (ArithmeticError, KeyError, TypeError, ValueError, RuntimeError) as exc:
            approved = {
                "allowed": False,
                "reason": f"central risk preflight failed: {type(exc).__name__}",
            }

        self.state.record_risk_decision(
            f"risk-{uuid.uuid4().hex}",
            bingx_symbol,
            approved["allowed"],
            approved["reason"],
            equity=equity,
            available_margin=available_margin,
            reserved_margin=reserved_margin,
            proposed_notional=sized["notional"],
            required_margin=approved.get("required_margin", sized["required_margin"]),
            details={
                "stage": "central_futures_gate",
                "spread_bps": str(spread_bps if "spread_bps" in locals() else 0),
                "liquidity_usd": str(liquidity if "liquidity" in locals() else 0),
                "correlated_exposure": str(
                    correlated_exposure if "correlated_exposure" in locals() else 0
                ),
            },
        )
        if not approved["allowed"]:
            return {"opened": False, "reason": approved["reason"]}

        contract_size = Decimal(str(market.get("contractSize") or 1))
        spec = ContractSpec.create(
            bingx_symbol,
            contract_size=contract_size,
            minimum_quantity=minimum_quantity,
            quantity_step=quantity_step,
            price_step=price_step,
        )
        quantity = contract_quantity(spec, Decimal(str(sized["notional"])), entry)
        if quantity <= 0:
            return {"opened": False, "reason": "Rounded quantity is zero"}

        stop_distance = Decimal(str(signal.stop_distance))
        stop_price = (
            entry - stop_distance
            if signal.side == "buy"
            else entry + stop_distance
        )
        take_profit = (
            entry + Decimal(2) * stop_distance
            if signal.side == "buy"
            else entry - Decimal(2) * stop_distance
        )
        client_order_id = self.gateway.new_client_order_id()
        intent = {
            "position_side": position_side,
            "entry_price": entry,
            "stop_price": stop_price,
            "take_profit_price": take_profit,
        }
        self.state.create_order(
            client_order_id,
            bingx_symbol,
            signal.side,
            "market",
            quantity,
            price=None,
            intent=intent,
            strategy="ensemble",
        )
        self.state.transition(client_order_id, "VALIDATED")
        self.state.transition(client_order_id, "SUBMITTED")

        result = self.gateway.submit_market_order(
            bingx_symbol,
            side,
            quantity,
            client_order_id,
        )
        exchange_id = result.get("orderId")
        result_state = str(result.get("state", "UNKNOWN"))
        if result_state in {"ACKNOWLEDGED", "PARTIALLY_FILLED", "FILLED"}:
            self.state.transition(
                client_order_id,
                result_state,
                exchange_order_id=exchange_id,
                raw_response=result,
            )
        elif result_state == "REJECTED":
            self.state.transition(
                client_order_id,
                "REJECTED",
                raw_response=result,
            )
            return {
                "opened": False,
                "reason": "Exchange rejected the entry order",
                "clientOrderId": client_order_id,
            }
        else:
            self.state.transition(
                client_order_id,
                "UNKNOWN",
                raw_response=result,
            )
            self.state.set_emergency_halt(
                True,
                f"Ambiguous entry outcome for {bingx_symbol}",
            )
            self.state.record_engine_health(
                "HALTED",
                exchange=getattr(self,"environment","PRODUCTION"),
                market_data="HEALTHY",
                error_type="AMBIGUOUS_ENTRY_OUTCOME",
            )
            return {
                "opened": False,
                "halted": True,
                "ambiguous": True,
                "reason": "Exchange outcome requires reconciliation",
                "clientOrderId": client_order_id,
            }

        final = self._finalize_entry_order(
            client_order_id, exchange_id, bingx_symbol,
        )
        if not final["verified"]:
            self.state.set_emergency_halt(
                True,
                f"Entry outcome not confirmed for {bingx_symbol}",
            )
            self.state.record_engine_health(
                "HALTED",
                exchange=getattr(self,"environment","PRODUCTION"),
                market_data="HEALTHY",
                error_type="UNVERIFIED_FILL",
            )
            return {
                "opened": True,
                "protected": False,
                "halted": True,
                "reason": final["reason"],
                "notional": sized["notional"],
                "clientOrderId": client_order_id,
                "exchangeOrderId": exchange_id,
            }

        filled_quantity = final["filled_quantity"]
        if filled_quantity == 0:
            return {
                "opened": False,
                "protected": False,
                "reason": "Entry order ended without a fill",
                "clientOrderId": client_order_id,
                "exchangeOrderId": exchange_id,
            }
        if filled_quantity > quantity:
            self.state.set_emergency_halt(
                True,
                f"Exchange fill exceeds submitted quantity for {bingx_symbol}",
            )
            return {
                "opened": True,
                "protected": False,
                "halted": True,
                "reason": "Exchange fill quantity exceeds submitted quantity",
                "clientOrderId": client_order_id,
                "exchangeOrderId": exchange_id,
            }
        protection_quantity = filled_quantity

        protection_verified = False
        protection_error_type = None
        if final["state"] in {"FILLED", "CANCELLED"} and exchange_id:
            try:
                stop_client_id = f"onyx-protection-sl-{uuid.uuid4().hex}"
                take_client_id = f"onyx-protection-tp-{uuid.uuid4().hex}"
                stop_params = {
                    "symbol": bingx_symbol,
                    "order_type": "STOP_MARKET",
                    "side": "SELL" if side == "BUY" else "BUY",
                    "quantity": protection_quantity,
                    "stop_price": stop_price,
                    "position_side": position_side,
                    "client_order_id": stop_client_id,
                }
                take_params = {
                    "symbol": bingx_symbol,
                    "order_type": "TAKE_PROFIT_MARKET",
                    "side": "SELL" if side == "BUY" else "BUY",
                    "quantity": protection_quantity,
                    "stop_price": take_profit,
                    "position_side": position_side,
                    "client_order_id": take_client_id,
                }
                if position_side == "BOTH":
                    stop_params["reduce_only"] = True
                    take_params["reduce_only"] = True
                stop_order = self.gateway.submit_order(**stop_params)
                take_order = self.gateway.submit_order(**take_params)
                protection_ids = (
                    stop_order.get("orderId"),
                    take_order.get("orderId"),
                )
                if all(protection_ids):
                    position_payload = self.client.positions(
                        symbol=bingx_symbol,
                        currency=self.currency,
                    ).get("data")
                    open_payload = self.client.open_orders(
                        symbol=bingx_symbol,
                        currency=self.currency,
                    ).get("data")
                    positions = (
                        position_payload if isinstance(position_payload, list) else []
                    )
                    open_orders = (
                        _order_rows(open_payload) or []
                    )
                    matching_positions = [
                        position for position in positions
                        if isinstance(position, dict)
                        and str(position.get("symbol", "")) == bingx_symbol
                        and str(position.get("positionSide", "")).upper()
                            in {position_side, "BOTH"}
                        and abs(Decimal(str(position.get("positionAmt", "0"))))
                            == protection_quantity
                    ]
                    if len(matching_positions) == 1:
                        verified = self._verified_protection_orders(
                            matching_positions[0], open_orders,
                        )
                        types = {
                            item["protection_type"] for item in verified
                        }
                        protection_verified = types == {
                            "STOP_LOSS", "TAKE_PROFIT",
                        }
                        if protection_verified:
                            for item in verified:
                                self.state.save_protection_order(
                                    item["exchange_order_id"],
                                    item["protection_type"],
                                    item["symbol"],
                                    item["side"],
                                    item["quantity"],
                                    item["trigger_price"],
                                    status=item["status"],
                                    client_order_id=item["client_order_id"],
                                    parent_client_order_id=client_order_id,
                                    verified=True,
                                    raw_response=item["raw_response"],
                                )
            except Exception as exc:
                protection_verified = False
                protection_error_type = type(exc).__name__

        if not protection_verified:
            self.state.set_emergency_halt(
                True,
                f"Protective order not verified for {bingx_symbol}",
            )
            self.state.record_engine_health(
                "HALTED",
                exchange=getattr(self,"environment","PRODUCTION"),
                market_data="HEALTHY",
                error_type=protection_error_type or "UNVERIFIED_PROTECTION",
            )
            return {
                "opened": True,
                "protected": False,
                "halted": True,
                "reason": "Protective order was not verified",
                "notional": sized["notional"],
                "clientOrderId": client_order_id,
                "exchangeOrderId": exchange_id,
            }

        return {
            "opened": True,
            "protected": True,
            "notional": sized["notional"],
            "quantity": quantity,
            "stopPrice": stop_price,
            "takeProfitPrice": take_profit,
            "clientOrderId": client_order_id,
            "exchangeOrderId": exchange_id,
        }

    def _report_startup_failure(self, exc, phase, attempt, *, recovering, time_sync):
        halted = bool(self.state.operating_state().get("emergency_halt"))
        status = "HALTED" if halted else "ERROR"
        self.state.record_engine_health(
            status,
            exchange=getattr(self, "environment", "PRODUCTION"),
            market_data="UNAVAILABLE",
            error_type=type(exc).__name__,
        )
        blocked_status = (
            "AUTHENTICATION_BLOCKED"
            if isinstance(exc, BingXAPIError) and exc.status in {401, 403}
            else "RECONCILIATION_BLOCKED"
            if phase == "reconciliation"
            else "STARTUP_BLOCKED"
        )
        report = {
            "mode": CFG.mode,
            "status": "RECOVERING" if recovering else blocked_status,
            "phase": phase,
            "attempt": attempt,
            "error_type": type(exc).__name__,
            "time_sync": time_sync,
        }
        if isinstance(exc, BingXAPIError):
            report.update({
                "endpoint": exc.path,
                "method": exc.method,
                "http_status": exc.status,
                "business_code": exc.code,
                "exchange_message": exc.exchange_message,
            })
            if exc.status in {401, 403}:
                report["category"] = "authentication_or_permission"
            elif exc.status in {418, 429} or exc.code == 100410:
                report["category"] = "rate_limit"
            else:
                report["category"] = "exchange_error"
        elif isinstance(exc, BingXError):
            report["category"] = "connectivity"
        else:
            report["category"] = "reconciliation_or_configuration"
        print(json.dumps(report), file=sys.stderr, flush=True)

    def _startup(self):
        self.state.record_engine_health(
            "RECONCILING",
            exchange=getattr(self,"environment","PRODUCTION"),
            market_data="NOT_OBSERVED",
        )
        # Only the read-only authentication probe is retried. Reconciliation can
        # modify protective orders and must not be blindly repeated on failure.
        for attempt in range(1, 4):
            phase = "server_time"
            time_sync = "unavailable"
            try:
                self.client.sync_time()
                time_sync = "ok"
                phase = "account_balance"
                self.client.account_balance(currency=self.currency)
                break
            except BingXError as exc:
                if isinstance(exc, BingXAPIError):
                    transient = (
                        exc.code == 100410 or exc.status in {418, 429}
                        or (exc.status is not None and 500 <= exc.status < 600)
                    )
                else:
                    transient = True
                self._report_startup_failure(
                    exc, phase, attempt, recovering=transient, time_sync=time_sync,
                )
                if not transient:
                    return "blocked"
                delay = 2 ** (attempt - 1)
                rate_limited = False
                if isinstance(exc, BingXAPIError):
                    if exc.code == 100410:
                        rate_limited = True
                        delay = max(delay, exc.retry_after or 300)
                    elif exc.status in {418, 429}:
                        rate_limited = True
                        delay = max(delay, exc.retry_after or 30)
                if delay > 3600:
                    return "blocked"
                if attempt < 3 or rate_limited:
                    time.sleep(delay)
                if attempt == 3:
                    return "transient"
            except Exception as exc:
                self._report_startup_failure(
                    exc, phase, attempt, recovering=False, time_sync=time_sync,
                )
                return "blocked"
        try:
            self.reconcile()
        except Exception as exc:
            self._report_startup_failure(
                exc, "reconciliation", 1, recovering=False, time_sync="previously_ok",
            )
            return "blocked"
        return "ready"

    def run_forever(self, interval=None):
        interval = float(interval or CFG.scan_interval)
        startup = self._startup()
        if startup != "ready":
            return 75 if startup == "transient" else 78

        stream_thread = threading.Thread(
            target=self._stream_loop,
            name="onyx-bingx-private-stream",
            daemon=True,
        )
        stream_thread.start()

        while True:
            control = self.state.operating_state()
            if control["desired_state"] == "STOPPED":
                if control["status"] == "STOPPING":
                    self._shutdown_positions()
                    if not self.state.operating_state()["emergency_halt"]:
                        self.state.set_operating_status("STOPPED")
                self.state.record_engine_health(
                    "HALTED" if self.state.operating_state()["emergency_halt"]
                    else "STOPPED",
                    exchange=getattr(self,"environment","PRODUCTION"),
                    market_data="NOT_OBSERVED",
                )
                time.sleep(interval)
                continue
            try:
                report = self.run_once()
                if (
                    "status" not in report
                    and not self.state.operating_state().get("emergency_halt")
                ):
                    self.state.set_operating_status("RUNNING")
                print(json.dumps(report, indent=2, default=str), flush=True)
            except Exception as exc:
                self.state.set_emergency_halt(
                    True,
                    f"Live engine fail-safe: {type(exc).__name__}",
                )
                self.state.record_engine_health(
                    "HALTED",
                    exchange=getattr(self,"environment","PRODUCTION"),
                    market_data="UNAVAILABLE",
                    error_type=type(exc).__name__,
                )
                print(json.dumps({
                    "mode": CFG.mode,
                    "status": "HALTED",
                    "error_type": type(exc).__name__,
                }), file=sys.stderr, flush=True)
            time.sleep(interval)

    def _stream_loop(self):
        try:
            self.stream.run_forever(
                on_private_message=lambda _payload: self.reconcile(),
            )
        except Exception as exc:
            self.state.record_engine_health(
                "ERROR",
                exchange=getattr(self,"environment","PRODUCTION"),
                market_data="DEGRADED",
                error_type=type(exc).__name__,
            )
            print(json.dumps({
                "mode": CFG.mode,
                "status": "PRIVATE_STREAM_ERROR",
                "error_type": type(exc).__name__,
            }), file=sys.stderr, flush=True)

    def _shutdown_positions(self):
        policy = os.getenv("LIVE_STOP_POSITION_POLICY", "FLATTEN").upper()
        if policy not in {"FLATTEN", "PRESERVE"}:
            self.state.set_emergency_halt(True, "Invalid STOP position policy")
            return

        protection_types = {
            "STOP_MARKET", "STOP", "TAKE_PROFIT_MARKET", "TAKE_PROFIT",
        }

        def read_orders():
            orders = _order_rows(
                self.client.open_orders(
                    currency=getattr(self, "currency", "USDT")
                ).get("data")
            )
            if orders is None:
                raise ValueError("STOP open orders unavailable")
            return orders

        def entry_orders(orders):
            entries = []
            for order in orders:
                order_type = str(order.get("type", "")).upper()
                position_side = str(order.get("positionSide", "")).upper()
                side = str(order.get("side", "")).upper()
                symbol = order.get("symbol")
                order_id = order.get("orderID", order.get("orderId"))
                if not isinstance(symbol, str) or not symbol or order_id in (None, ""):
                    raise ValueError("STOP order identity unavailable")
                if order_type in protection_types:
                    hedge_close = (position_side, side) in {
                        ("LONG", "SELL"), ("SHORT", "BUY"),
                    }
                    one_way_close = (
                        position_side == "BOTH" and side in {"BUY", "SELL"}
                        and (
                            order.get("reduceOnly") in (True, "true", "TRUE")
                            or order.get("closePosition") in (True, "true", "TRUE")
                        )
                    )
                    if not hedge_close and not one_way_close:
                        raise ValueError("STOP cannot classify a conditional order safely")
                    continue
                reduce_only = order.get("reduceOnly")
                if (
                    order_type not in {"LIMIT", "MARKET"}
                    or (position_side, side) not in {
                        ("LONG", "BUY"), ("SHORT", "SELL"),
                    }
                    or reduce_only not in (None, False, "false", "FALSE")
                    or order.get("closePosition") not in (
                        None, False, "false", "FALSE",
                    )
                ):
                    raise ValueError("STOP cannot classify an open order safely")
                entries.append((symbol, str(order_id)))
            return entries

        try:
            for symbol, order_id in entry_orders(read_orders()):
                self.client.cancel_order(symbol, order_id=order_id)
            remaining_orders = read_orders()
            if entry_orders(remaining_orders):
                raise RuntimeError("STOP entry cancellation not confirmed")
        except Exception as exc:
            self.state.set_emergency_halt(
                True,
                f"STOP entry cancellation unconfirmed: {type(exc).__name__}",
            )
            print(json.dumps({
                "mode": CFG.mode,
                "event": "STOP_CANCEL_ERROR",
                "error_type": type(exc).__name__,
            }), file=sys.stderr, flush=True)
            return

        if policy == "PRESERVE":
            try:
                self.reconcile()
            except Exception as exc:
                self.state.set_emergency_halt(
                    True,
                    f"STOP preserve reconciliation failed: {type(exc).__name__}",
                )
            return
        try:
            positions = self.client.positions(currency=getattr(self,"currency","USDT")).get("data")
            if not isinstance(positions, list):
                raise ValueError("STOP positions unavailable")
            position_ids = []
            for position in positions:
                quantity = Decimal(str(position["positionAmt"]))
                if not quantity.is_finite():
                    raise ValueError("STOP position quantity unavailable")
                if quantity:
                    position_id = position.get("positionId")
                    if position_id in (None, ""):
                        raise ValueError("STOP position identity unavailable")
                    position_ids.append(str(position_id))
            for position_id in position_ids:
                self.client.close_position(position_id)
            positions = self.client.positions(currency=getattr(self,"currency","USDT")).get("data")
            if not isinstance(positions, list):
                raise ValueError("STOP positions unavailable after close")
            self.state.reconcile_positions(positions)
            for position in positions:
                quantity = Decimal(str(position["positionAmt"]))
                if not quantity.is_finite() or quantity:
                    raise RuntimeError("STOP position close not confirmed")
            remaining_orders = read_orders()
            self.state.reconcile_open_orders(remaining_orders)
            if remaining_orders:
                raise RuntimeError("STOP outstanding orders require operator review")
        except Exception as exc:
            self.state.set_emergency_halt(
                True,
                f"STOP reconciliation failed: {type(exc).__name__}",
            )
            print(json.dumps({
                "mode": CFG.mode,
                "event": "STOP_POSITION_ERROR",
                "error_type": type(exc).__name__,
            }), file=sys.stderr, flush=True)


# Backwards-compatible name for existing imports.
ResearchEngine = PaperTradingEngine
