"""Persistent, USD-denominated paper broker. No exchange orders."""
from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from .risk import RiskLimits, size_position


class PaperBroker:
    def __init__(self, db_path=None, starting_cash=100.0, limits=None):
        if not math.isfinite(starting_cash) or starting_cash <= 0:
            raise ValueError("starting_cash must be positive and finite")

        self.db_path = str(
            db_path or os.getenv(
                "ONYX_DB",
                str(Path(__file__).resolve().parent.parent / "data" / "onyx.db")
            )
        )
        self.limits = limits or RiskLimits()
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS account (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    currency TEXT NOT NULL,
                    initial_cash REAL NOT NULL,
                    cash REAL NOT NULL,
                    peak_equity REAL NOT NULL,
                    day_start_equity REAL NOT NULL,
                    day_key TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL UNIQUE,
                    side TEXT NOT NULL CHECK(side IN ('long','short')),
                    quantity REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    entry_notional REAL NOT NULL,
                    entry_fee REAL NOT NULL,
                    stop_price REAL NOT NULL,
                    target_price REAL NOT NULL,
                    mark_price REAL NOT NULL,
                    opened_at REAL NOT NULL,
                    strategy TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    exit_price REAL NOT NULL,
                    gross_pnl REAL NOT NULL,
                    entry_fee REAL NOT NULL,
                    exit_fee REAL NOT NULL,
                    net_pnl REAL NOT NULL,
                    strategy TEXT NOT NULL,
                    opened_at REAL NOT NULL,
                    closed_at REAL NOT NULL,
                    reason TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    event TEXT NOT NULL,
                    details TEXT NOT NULL
                );
            """)

            # Initialise only once. Never reset an existing account on restart.
            db.execute("""
                INSERT OR IGNORE INTO account
                (id,currency,initial_cash,cash,peak_equity,
                 day_start_equity,day_key,created_at)
                VALUES (1,'USD',?,?,?,?,?,?)
            """, (
                starting_cash, starting_cash, starting_cash,
                starting_cash, datetime.now(timezone.utc).date().isoformat(),
                time.time()
            ))

    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA journal_mode=WAL")
        return db

    @staticmethod
    def _positive(value, name):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} must be numeric")
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be positive and finite")

    def _positions(self, db):
        return db.execute("SELECT * FROM positions ORDER BY id").fetchall()

    def _equity(self, db):
        account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
        positions = self._positions(db)
        equity = float(account["cash"])

        for p in positions:
            mark = float(p["mark_price"])
            qty = float(p["quantity"])
            entry = float(p["entry_price"])
            direction = 1.0 if p["side"] == "long" else -1.0
            gross = direction * (mark - entry) * qty
            estimated_exit_fee = mark * qty * self.limits.fee_rate
            equity += float(p["entry_notional"]) + gross - estimated_exit_fee

        return equity

    def _exposure(self, db):
        return sum(
            float(p["mark_price"]) * float(p["quantity"])
            for p in self._positions(db)
        )

    def _event(self, db, event, details):
        db.execute(
            "INSERT INTO events(timestamp,event,details) VALUES(?,?,?)",
            (time.time(), event, json.dumps(details, sort_keys=True))
        )

    def snapshot(self):
        with self._db() as db:
            db.execute("BEGIN")
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            positions = self._positions(db)
            equity = self._equity(db)
            exposure = self._exposure(db)

            today = datetime.now(timezone.utc).date().isoformat()
            if account["day_key"] != today:
                db.execute(
                    "UPDATE account SET day_key=?,day_start_equity=? WHERE id=1",
                    (today, equity)
                )
                account = db.execute(
                    "SELECT * FROM account WHERE id=1"
                ).fetchone()

            peak = max(float(account["peak_equity"]), equity)
            db.execute(
                "UPDATE account SET peak_equity=? WHERE id=1", (peak,)
            )

            realised = db.execute(
                "SELECT COALESCE(SUM(net_pnl),0) AS pnl FROM trades"
            ).fetchone()["pnl"]

            unrealised = equity - float(account["cash"]) - sum(
                float(p["entry_notional"]) for p in positions
            )

            return {
                "currency": "USD",
                "initial_cash": float(account["initial_cash"]),
                "cash": float(account["cash"]),
                "equity": equity,
                "available_cash": float(account["cash"]),
                "realised_pnl": float(realised),
                "unrealised_pnl": unrealised,
                "peak_equity": peak,
                "drawdown_pct": max(0.0, (peak - equity) / peak * 100),
                "daily_loss_pct": max(
                    0.0,
                    (float(account["day_start_equity"]) - equity)
                    / float(account["day_start_equity"]) * 100
                ),
                "gross_exposure": exposure,
                "open_positions": [dict(p) for p in positions],
                "position_count": len(positions),
                "mode": "PAPER",
                "live_orders_enabled": False
            }

    def open_position(self, symbol, side, price, stop_distance,
                      strategy="ensemble", target_r=2.0):
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol required")
        if side not in {"buy", "sell"}:
            raise ValueError("side must be buy or sell")
        self._positive(price, "price")
        self._positive(stop_distance, "stop_distance")
        self._positive(target_r, "target_r")

        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            account = db.execute(
                "SELECT * FROM account WHERE id=1"
            ).fetchone()

            today = datetime.now(timezone.utc).date().isoformat()
            if account["day_key"] != today:
                equity_for_rollover = self._equity(db)
                db.execute(
                    "UPDATE account SET day_key=?, day_start_equity=? WHERE id=1",
                    (today, equity_for_rollover)
                )
                account = db.execute(
                    "SELECT * FROM account WHERE id=1"
                ).fetchone()

            equity = self._equity(db)
            cash = float(account["cash"])
            exposure = self._exposure(db)

            if db.execute(
                "SELECT 1 FROM positions WHERE symbol=?", (symbol,)
            ).fetchone():
                return {"opened": False, "reason": "position already open"}

            day_start = float(account["day_start_equity"])
            peak = float(account["peak_equity"])

            if equity <= 0 or cash <= 0:
                return {"opened": False, "reason": "no positive equity or cash"}

            if equity <= day_start * (1 - self.limits.max_daily_loss_pct):
                return {"opened": False, "reason": "daily loss limit reached"}

            if equity <= peak * (1 - self.limits.max_drawdown_pct):
                return {"opened": False, "reason": "drawdown kill switch active"}

            sizing = size_position(
                equity=equity,
                price=price,
                stop_distance=stop_distance,
                limits=self.limits,
                current_exposure=exposure,
                day_start_equity=day_start,
                peak_equity=peak,
                available_cash=cash,
            )

            if not sizing["allowed"]:
                return {
                    "opened": False,
                    "reason": sizing["reason"],
                    "sizing": sizing,
                }

            quantity = sizing["quantity"]
            notional = sizing["notional"]

            direction = 1 if side == "buy" else -1
            fill = price * (
                1 + self.limits.slippage_rate * direction
            )
            entry_notional = fill * quantity
            entry_fee = entry_notional * self.limits.fee_rate
            total_debit = entry_notional + entry_fee

            if total_debit > cash:
                return {"opened": False, "reason": "insufficient cash"}

            stop_price = (
                fill - stop_distance if side == "buy"
                else fill + stop_distance
            )
            target_distance = stop_distance * target_r
            target_price = (
                fill + target_distance if side == "buy"
                else fill - target_distance
            )

            db.execute(
                "UPDATE account SET cash=cash-? WHERE id=1",
                (total_debit,)
            )
            db.execute("""
                INSERT INTO positions
                (symbol,side,quantity,entry_price,entry_notional,
                 entry_fee,stop_price,target_price,mark_price,
                 opened_at,strategy)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)
            """, (
                symbol, "long" if side == "buy" else "short",
                quantity, fill, entry_notional, entry_fee,
                stop_price, target_price, fill, time.time(), strategy
            ))

            self._event(db, "POSITION_OPENED", {
                "symbol": symbol, "side": side,
                "quantity": quantity, "entry": fill,
                "notional": entry_notional, "fee": entry_fee,
                "equity_before": equity, "strategy": strategy
            })

            return {
                "opened": True, "symbol": symbol, "side": side,
                "quantity": quantity, "entry_price": fill,
                "notional": entry_notional, "entry_fee": entry_fee,
                "stop_price": stop_price, "target_price": target_price,
                "equity_before": equity,
                "account": {"cash": cash - total_debit, "equity_before": equity}
            }

    def close_position(self, symbol, price, reason="signal"):
        self._positive(price, "price")

        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            p = db.execute(
                "SELECT * FROM positions WHERE symbol=?", (symbol,)
            ).fetchone()

            if p is None:
                return {"closed": False, "reason": "position not found"}

            qty = float(p["quantity"])
            entry = float(p["entry_price"])
            side = p["side"]
            direction = 1.0 if side == "long" else -1.0

            # Long exits sell; short exits buy.
            exit_fill = price * (
                1 - self.limits.slippage_rate * direction
            )
            exit_notional = exit_fill * qty
            exit_fee = exit_notional * self.limits.fee_rate
            gross = direction * (exit_fill - entry) * qty
            entry_fee = float(p["entry_fee"])
            net = gross - entry_fee - exit_fee

            if side == "long":
                cash_credit = exit_notional - exit_fee
            else:
                cash_credit = float(p["entry_notional"]) + gross - exit_fee

            db.execute(
                "UPDATE account SET cash=cash+? WHERE id=1",
                (cash_credit,)
            )
            db.execute("""
                INSERT INTO trades
                (symbol,side,quantity,entry_price,exit_price,gross_pnl,
                 entry_fee,exit_fee,net_pnl,strategy,opened_at,closed_at,reason)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                symbol, side, qty, entry, exit_fill, gross,
                entry_fee, exit_fee, net, p["strategy"],
                p["opened_at"], time.time(), reason
            ))
            db.execute("DELETE FROM positions WHERE symbol=?", (symbol,))

            self._event(db, "POSITION_CLOSED", {
                "symbol": symbol, "side": side,
                "exit": exit_fill, "gross_pnl": gross,
                "net_pnl": net, "reason": reason
            })

            return {
                "closed": True, "symbol": symbol, "side": side,
                "exit_price": exit_fill, "gross_pnl": gross,
                "net_pnl": net, "reason": reason
            }

    def manage_positions(self, prices):
        """Manage positions using executable bid/ask prices."""
        results = []

        with self._db() as db:
            rows = self._positions(db)

        for p in rows:
            symbol = p["symbol"]
            if symbol not in prices:
                continue

            quote = prices[symbol]

            if isinstance(quote, dict):
                bid = float(quote["bid"])
                ask = float(quote["ask"])
                self._positive(bid, f"{symbol} bid")
                self._positive(ask, f"{symbol} ask")
                if ask < bid:
                    raise ValueError(f"{symbol}: crossed market")
                price = bid if p["side"] == "long" else ask
            else:
                price = float(quote)
                self._positive(price, f"{symbol} mark")

            side = p["side"]

            with self._db() as db:
                db.execute(
                    "UPDATE positions SET mark_price=? WHERE symbol=?",
                    (price, symbol)
                )

            if side == "long":
                reason = (
                    "stop_loss" if price <= p["stop_price"]
                    else "take_profit" if price >= p["target_price"]
                    else None
                )
            else:
                reason = (
                    "stop_loss" if price >= p["stop_price"]
                    else "take_profit" if price <= p["target_price"]
                    else None
                )

            if reason:
                results.append(
                    self.close_position(symbol, price, reason)
                )

        return results

    def history(self, limit=100):
        limit = max(1, min(int(limit), 1000))
        with self._db() as db:
            return [
                dict(r) for r in db.execute(
                    "SELECT * FROM trades ORDER BY id DESC LIMIT ?",
                    (limit,)
                ).fetchall()
            ]

    def recent_events(self, limit=100):
        limit = max(1, min(int(limit), 1000))
        with self._db() as db:
            return [
                dict(r) for r in db.execute(
                    "SELECT * FROM events ORDER BY id DESC LIMIT ?",
                    (limit,)
                ).fetchall()
            ]
