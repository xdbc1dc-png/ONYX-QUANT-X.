"""Automatic market scanner and paper-only execution engine."""
import json
import math
import os
import sqlite3
import sys
import threading
import time

import pandas as pd

from .bingx_client import BingXAPIError, BingXClient
from .bingx_stream import BingXStream
from .config import CFG
from .exchange_gateway import LiveExchangeGateway
from .exchange_state import ExchangeStateStore
from .exchanges import Venue
from .futures import ContractSpec, contract_quantity
from .paper import PaperBroker
from .risk import size_futures_order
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


class LiveTradingEngine:
    """Fail-closed BingX production engine."""

    def __init__(self, venue="bingx", symbols=None):
        CFG.validate()
        if CFG.mode != "LIVE":
            raise RuntimeError("LiveTradingEngine requires TRADING_MODE=LIVE")
        if not CFG.live_credentials_configured:
            raise RuntimeError(
                "LIVE CONFIGURED — AUTHENTICATION BLOCKED: "
                "BINGX_API_KEY and BINGX_API_SECRET are required"
            )
        self.symbols = list(symbols or CFG.symbols)
        self.client = BingXClient()
        self.gateway = LiveExchangeGateway(
            enabled=True,
            client=self.client,
        )
        self.state = ExchangeStateStore(CFG.db_path)
        self.venue = Venue(venue)
        self.stream = BingXStream(self.client, self.state)
        self.ready = False
        self._markets_loaded = False

    def reconcile(self):
        """Authenticate and reconcile all authoritative BingX state."""
        server_time = self.client.sync_time()
        balance_payload = self.client.account_balance(currency="USDT")
        positions_payload = self.client.positions(currency="USDT")
        orders_payload = self.client.open_orders(currency="USDT")
        contracts_payload = self.client.contracts()
        mode_payload = self.client.position_mode()

        balance_data = balance_payload.get("data")
        position_data = positions_payload.get("data")
        order_data = orders_payload.get("data")
        contract_data = contracts_payload.get("data")
        if not isinstance(balance_data, dict):
            raise RuntimeError("BingX account balance response is unavailable")
        if not isinstance(position_data, list):
            raise RuntimeError("BingX positions response is unavailable")
        if not isinstance(order_data, list):
            raise RuntimeError("BingX open-orders response is unavailable")
        if not isinstance(contract_data, list):
            raise RuntimeError("BingX contract metadata is unavailable")

        aliases = {
            "asset": balance_data.get("asset", "USDT"),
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
        income_payload = self.client.income(limit=100)
        income_data = income_payload.get("data")
        if isinstance(income_data, list):
            self.state.record_income(income_data)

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

        market_health = "UNAVAILABLE"
        try:
            ticker_payload = self.client.ticker()
            if isinstance(ticker_payload.get("data"), (dict, list)):
                market_health = "HEALTHY"
        except BingXAPIError:
            market_health = "UNAVAILABLE"

        self.ready = True
        self.state.record_engine_health(
            "READY",
            exchange="PRODUCTION",
            market_data=market_health,
            reconciled=True,
            scan_completed=True,
        )
        self.state.set_operating_status("READY")
        return {
            "server_time_ms": server_time,
            "account": account,
            "positions": position_data,
            "open_orders": order_data,
            "contracts": len(contract_data),
            "active_contracts": len(active_symbols),
            "position_mode": mode_payload.get("data"),
        }

    def run_once(self):
        if not self.ready:
            reconciliation = self.reconcile()
        else:
            reconciliation = None

        control = self.state.operating_state()
        if control["desired_state"] != "RUNNING":
            return {
                "timestamp": time.time(),
                "mode": "LIVE",
                "status": "STOPPED",
                "reconciliation": reconciliation,
                "live_trading_enabled": True,
            }

        emergency = control["emergency_halt"]
        if emergency:
            return {
                "timestamp": time.time(),
                "mode": "LIVE",
                "status": "HALTED",
                "reason": control["halt_reason"],
                "live_trading_enabled": True,
            }

        try:
            reconciliation = self.reconcile()
        except Exception as exc:
            self.state.record_engine_health(
                "ERROR",
                exchange="PRODUCTION",
                market_data="UNAVAILABLE",
                error_type=type(exc).__name__,
            )
            return {
                "timestamp": time.time(),
                "mode": "LIVE",
                "status": "RECONCILIATION_ERROR",
                "error": str(exc),
                "live_trading_enabled": True,
            }

        snapshot = self.state.live_snapshot()
        account = snapshot["account"]
        if account is None:
            raise RuntimeError("live account snapshot is unavailable")
        equity = float(account["equity"])
        available_margin = float(account["available_margin"])

        results = []
        active_symbols = self.symbols or [
            item["symbol"]
            for item in snapshot["positions"]
            if item["symbol"]
        ]
        if not active_symbols:
            active_symbols = sorted(
                str(symbol)
                for symbol in {
                    item.get("symbol")
                    for item in self.client.contracts().get("data", [])
                }
                if isinstance(symbol, str) and symbol.endswith("-USDT")
            )[:50]

        current_exposure = sum(
            abs(float(position["quantity"]) * float(position["mark_price"] or position["entry_price"]))
            for position in snapshot["positions"]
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
                }
                signal = ensemble(parts)
                execution = {"opened": False, "reason": "No qualifying live signal"}
                if signal.side in {"buy", "sell"}:
                    execution = self._submit_live_signal(
                        symbol,
                        market_symbol,
                        snap,
                        signal,
                        equity,
                        available_margin,
                        current_exposure,
                    )
                    if execution.get("opened"):
                        current_exposure += float(execution["notional"])
                results.append({
                    "venue": "bingx",
                    "symbol": symbol,
                    "mode": "LIVE",
                    "bid": snap["bid"],
                    "ask": snap["ask"],
                    "signal": signal.__dict__,
                    "strategies": {key: value.__dict__ for key, value in parts.items()},
                    "execution": execution,
                    "live_order_submitted": execution.get("opened", False),
                })
            except Exception as exc:
                results.append({
                    "symbol": symbol,
                    "mode": "LIVE",
                    "status": "SCAN_ERROR",
                    "error": str(exc),
                    "live_order_submitted": False,
                })

        self.state.record_engine_health(
            "RUNNING",
            exchange="PRODUCTION",
            market_data="HEALTHY",
            reconciled=True,
            scan_completed=True,
        )
        return {
            "timestamp": time.time(),
            "mode": "LIVE",
            "currency": "USD",
            "account": snapshot["account"],
            "results": results,
            "live_trading_enabled": True,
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

    def _submit_live_signal(
        self, bingx_symbol, ccxt_symbol, snap, signal,
        equity, available_margin, current_exposure,
    ):
        market = self.venue.markets().get(ccxt_symbol)
        if not isinstance(market, dict):
            return {"opened": False, "reason": "Contract metadata unavailable"}
        precision = market.get("precision") or {}
        limits = market.get("limits") or {}
        quantity_step = float(precision.get("amount") or 0)
        price_step = float(precision.get("price") or 0)
        minimum_quantity = float((limits.get("amount") or {}).get("min") or 0)
        minimum_notional = float((limits.get("cost") or {}).get("min") or 5)
        if quantity_step <= 0 or price_step <= 0:
            return {"opened": False, "reason": "Invalid contract precision"}

        entry = float(snap["ask"]) if signal.side == "buy" else float(snap["bid"])
        leverage = 5
        try:
            leverage_payload = self.client.leverage(bingx_symbol)
            leverage_data = leverage_payload.get("data")
            if isinstance(leverage_data, dict):
                leverage = int(
                    leverage_data.get("longLeverage")
                    or leverage_data.get("shortLeverage")
                    or 5
                )
        except BingXAPIError:
            pass

        sized = size_futures_order(
            equity=equity,
            available_margin=available_margin,
            reserved_margin=0,
            price=entry,
            stop_distance=float(signal.stop_distance),
            leverage=leverage,
            current_exposure=current_exposure,
            quantity_step=quantity_step,
            minimum_quantity=minimum_quantity,
            minimum_notional=minimum_notional,
        )
        if not sized["allowed"]:
            return {"opened": False, "reason": sized["reason"]}

        contract_size = float(market.get("contractSize") or 1)
        spec = ContractSpec.create(
            bingx_symbol,
            contract_size=contract_size,
            minimum_quantity=minimum_quantity,
            quantity_step=quantity_step,
            price_step=price_step,
        )
        quantity = float(contract_quantity(spec, sized["notional"], entry))
        if quantity <= 0:
            return {"opened": False, "reason": "Rounded quantity is zero"}

        side = "BUY" if signal.side == "buy" else "SELL"
        position_side = "LONG" if signal.side == "buy" else "SHORT"
        stop_price = entry - float(signal.stop_distance) if signal.side == "buy" else entry + float(signal.stop_distance)
        take_profit = entry + 2 * float(signal.stop_distance) if signal.side == "buy" else entry - 2 * float(signal.stop_distance)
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
        else:
            self.state.transition(
                client_order_id,
                "UNKNOWN",
                raw_response=result,
            )
            return {
                "opened": False,
                "ambiguous": True,
                "reason": "Exchange outcome requires reconciliation",
                "clientOrderId": client_order_id,
            }

        if exchange_id:
            try:
                status = self.gateway.fetch_order(exchange_id, bingx_symbol)
                if status["state"] in {"FILLED", "PARTIALLY_FILLED"}:
                    self.state.transition(
                        client_order_id,
                        status["state"],
                        exchange_order_id=exchange_id,
                        raw_response=status,
                    )
            except BingXAPIError:
                pass

        protection_verified = False
        if result_state != "REJECTED" and exchange_id:
            try:
                stop_order = self.gateway.submit_order(
                    bingx_symbol,
                    "STOP_MARKET",
                    "SELL" if side == "BUY" else "BUY",
                    quantity,
                    stop_price=stop_price,
                    position_side=position_side,
                    reduce_only=True,
                )
                take_order = self.gateway.submit_order(
                    bingx_symbol,
                    "TAKE_PROFIT_MARKET",
                    "SELL" if side == "BUY" else "BUY",
                    quantity,
                    stop_price=take_profit,
                    position_side=position_side,
                    reduce_only=True,
                )
                protection_ids = (
                    stop_order.get("orderId"),
                    take_order.get("orderId"),
                )
                if all(protection_ids):
                    statuses = [
                        self.gateway.fetch_order(order_id, bingx_symbol)
                        for order_id in protection_ids
                    ]
                    protection_verified = all(
                        status["state"] in {
                            "ACKNOWLEDGED", "PARTIALLY_FILLED", "FILLED"
                        }
                        for status in statuses
                    )
            except (BingXAPIError, ValueError):
                protection_verified = False

        if not protection_verified:
            self.state.set_emergency_halt(
                True,
                f"Protective order not verified for {bingx_symbol}",
            )
            self.state.record_engine_health(
                "HALTED",
                exchange="PRODUCTION",
                market_data="HEALTHY",
                error_type="UNVERIFIED_PROTECTION",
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

    def run_forever(self, interval=None):
        interval = float(interval or CFG.scan_interval)
        self.state.record_engine_health(
            "RECONCILING",
            exchange="PRODUCTION",
            market_data="NOT_OBSERVED",
        )
        try:
            self.reconcile()
        except Exception as exc:
            self.state.record_engine_health(
                "AUTH_BLOCKED",
                exchange="PRODUCTION",
                market_data="UNAVAILABLE",
                error_type=type(exc).__name__,
            )
            print(json.dumps({
                "mode": "LIVE",
                "status": "LIVE CONFIGURED — AUTHENTICATION BLOCKED",
                "error": str(exc),
            }), file=sys.stderr, flush=True)
            while True:
                time.sleep(30)

        stream_thread = threading.Thread(
            target=self._stream_loop,
            name="onyx-bingx-private-stream",
            daemon=True,
        )
        stream_thread.start()

        while True:
            control = self.state.operating_state()
            if control["desired_state"] == "STOPPED":
                self._shutdown_positions()
                self.state.set_operating_status("STOPPED")
                self.state.record_engine_health(
                    "STOPPED",
                    exchange="PRODUCTION",
                    market_data="NOT_OBSERVED",
                )
                time.sleep(interval)
                continue
            try:
                self.state.set_operating_status("RUNNING")
                report = self.run_once()
                print(json.dumps(report, indent=2, default=str), flush=True)
            except Exception as exc:
                self.state.set_emergency_halt(
                    True,
                    f"Live engine fail-safe: {type(exc).__name__}",
                )
                self.state.record_engine_health(
                    "HALTED",
                    exchange="PRODUCTION",
                    market_data="UNAVAILABLE",
                    error_type=type(exc).__name__,
                )
                print(json.dumps({
                    "mode": "LIVE",
                    "status": "HALTED",
                    "error": str(exc),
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
                exchange="PRODUCTION",
                market_data="DEGRADED",
                error_type=type(exc).__name__,
            )
            print(json.dumps({
                "mode": "LIVE",
                "status": "PRIVATE_STREAM_ERROR",
                "error": str(exc),
            }), file=sys.stderr, flush=True)

    def _shutdown_positions(self):
        try:
            self.client.cancel_all_orders()
        except BingXAPIError as exc:
            print(json.dumps({
                "mode": "LIVE",
                "event": "STOP_CANCEL_ERROR",
                "error": str(exc),
            }), file=sys.stderr, flush=True)

        policy = os.getenv("LIVE_STOP_POSITION_POLICY", "FLATTEN").upper()
        if policy not in {"FLATTEN", "PRESERVE"}:
            policy = "FLATTEN"
        if policy == "PRESERVE":
            return
        try:
            positions = self.client.positions(currency="USDT").get("data")
            if isinstance(positions, list):
                for position in positions:
                    position_id = position.get("positionId")
                    if position_id not in (None, ""):
                        self.client.close_position(str(position_id))
            self.state.reconcile_positions(
                self.client.positions(currency="USDT").get("data") or []
            )
            self.state.reconcile_open_orders(
                self.client.open_orders(currency="USDT").get("data") or []
            )
        except Exception as exc:
            self.state.set_emergency_halt(
                True,
                f"STOP reconciliation failed: {type(exc).__name__}",
            )
            print(json.dumps({
                "mode": "LIVE",
                "event": "STOP_POSITION_ERROR",
                "error": str(exc),
            }), file=sys.stderr, flush=True)


# Backwards-compatible name for existing imports.
ResearchEngine = PaperTradingEngine
