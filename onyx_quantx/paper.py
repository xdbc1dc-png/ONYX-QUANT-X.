"""Persistent, USD-denominated paper broker. No exchange orders."""
from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

from .risk import RiskLimits, size_position, validate_risk_limits


class PaperBroker:
    def __init__(self, db_path=None, starting_cash=100.0, limits=None):
        if (
            isinstance(starting_cash, bool)
            or not isinstance(starting_cash, (int, float))
            or not math.isfinite(starting_cash)
            or starting_cash <= 0
        ):
            raise ValueError("starting_cash must be positive and finite")

        self.db_path = str(
            db_path or os.getenv(
                "ONYX_DB",
                str(Path(__file__).resolve().parent.parent / "data" / "onyx.db")
            )
        )
        self.limits = validate_risk_limits(limits or RiskLimits())
        if os.getenv("ONYX_REQUIRE_EXISTING_DB", "").lower() == "true":
            self._verify_existing_runtime_database(Path(self.db_path))
        else:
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

                CREATE TABLE IF NOT EXISTS operating_state (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    desired_state TEXT NOT NULL
                        CHECK(desired_state IN ('RUNNING','STOPPED')),
                    status TEXT NOT NULL
                        CHECK(status IN ('STARTING','RUNNING','STOPPING','STOPPED','ERROR')),
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS engine_health (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    status TEXT NOT NULL
                        CHECK(status IN ('STARTING','RUNNING','STOPPING','STOPPED','ERROR')),
                    market_data TEXT NOT NULL
                        CHECK(market_data IN ('NOT_OBSERVED','HEALTHY','DEGRADED','UNAVAILABLE')),
                    last_heartbeat REAL,
                    last_scan_at REAL,
                    scan_count INTEGER NOT NULL DEFAULT 0,
                    last_error_type TEXT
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
                starting_cash, datetime.now(UTC).date().isoformat(),
                time.time()
            ))
            db.execute("""
                INSERT OR IGNORE INTO operating_state
                (id,desired_state,status,updated_at)
                VALUES (1,'STOPPED','STOPPED',?)
            """, (time.time(),))
            db.execute("""
                INSERT OR IGNORE INTO engine_health
                (id,status,market_data,last_heartbeat,last_scan_at,scan_count,last_error_type)
                VALUES (1,'STOPPED','NOT_OBSERVED',NULL,NULL,0,NULL)
            """)

    @staticmethod
    def _verify_existing_runtime_database(path):
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("required PAPER database is missing")
        uri = path.resolve().as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=15)
        try:
            tables = {
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            required = {
                "account", "positions", "trades", "events",
                "operating_state", "engine_health",
            }
            if not required.issubset(tables):
                raise RuntimeError("required PAPER database is not initialized")
            columns = {
                "account": {row[1] for row in db.execute("PRAGMA table_info(account)")},
                "positions": {row[1] for row in db.execute("PRAGMA table_info(positions)")},
                "trades": {row[1] for row in db.execute("PRAGMA table_info(trades)")},
                "events": {row[1] for row in db.execute("PRAGMA table_info(events)")},
                "operating_state": {
                    row[1] for row in db.execute("PRAGMA table_info(operating_state)")
                },
                "engine_health": {
                    row[1] for row in db.execute("PRAGMA table_info(engine_health)")
                },
            }
            expected = {
                "account": {"id", "cash", "initial_cash"},
                "positions": {"id", "symbol", "quantity"},
                "trades": {"id", "symbol", "net_pnl"},
                "events": {"id", "event", "details"},
                "operating_state": {"id", "desired_state", "status"},
                "engine_health": {"id", "status", "market_data"},
            }
            if any(not expected[table].issubset(columns[table]) for table in required):
                raise RuntimeError("required PAPER database schema is incomplete")
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("required PAPER database integrity check failed")
            if db.execute(
                "SELECT count(*) FROM account WHERE id=1"
            ).fetchone()[0] != 1:
                raise RuntimeError("required PAPER account record is missing")
            if db.execute(
                "SELECT count(*) FROM operating_state WHERE id=1"
            ).fetchone()[0] != 1:
                raise RuntimeError("required PAPER operating state is missing")
        finally:
            db.close()

    def _db(self):
        if os.getenv("ONYX_REQUIRE_EXISTING_DB", "").lower() == "true":
            path = Path(self.db_path)
            if path.is_symlink() or not path.is_file():
                raise RuntimeError("required PAPER database is missing")
            uri = path.resolve().as_uri() + "?mode=rw"
            db = sqlite3.connect(uri, uri=True, timeout=15)
        else:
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

    @staticmethod
    def _stored_number(value, name, allow_zero=False):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"stored {name} is invalid") from exc
        if (
            not math.isfinite(number)
            or number < 0
            or (number == 0 and not allow_zero)
        ):
            raise ValueError(f"stored {name} is invalid")
        return number

    def _positions(self, db):
        return db.execute("SELECT * FROM positions ORDER BY id").fetchall()

    def _equity(self, db):
        account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
        if account is None:
            raise ValueError("paper account record is missing")
        positions = self._positions(db)
        equity = self._stored_number(account["cash"], "cash", allow_zero=True)

        for p in positions:
            mark = self._stored_number(p["mark_price"], "position mark")
            qty = self._stored_number(p["quantity"], "position quantity")
            entry = self._stored_number(p["entry_price"], "position entry")
            entry_notional = self._stored_number(
                p["entry_notional"], "position notional"
            )
            self._stored_number(p["entry_fee"], "position fee", allow_zero=True)
            if p["side"] not in {"long", "short"}:
                raise ValueError("stored position side is invalid")
            direction = 1.0 if p["side"] == "long" else -1.0
            gross = direction * (mark - entry) * qty
            estimated_exit_fee = mark * qty * self.limits.fee_rate
            equity += entry_notional + gross - estimated_exit_fee

        if not math.isfinite(equity) or equity < 0:
            raise ValueError("calculated paper equity is invalid")
        return equity

    def _refresh_account_markers(self, db, equity):
        account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
        if account is None:
            raise ValueError("paper account record is missing")
        if not math.isfinite(equity) or equity < 0:
            raise ValueError("cannot update risk markers for invalid equity")
        today = datetime.now(UTC).date().isoformat()
        day_start = self._stored_number(
            account["day_start_equity"], "day start equity"
        )
        recorded_peak = self._stored_number(account["peak_equity"], "peak equity")
        if account["day_key"] != today:
            day_start = equity
        peak = max(recorded_peak, equity)
        db.execute(
            "UPDATE account SET day_key=?,day_start_equity=?,peak_equity=? "
            "WHERE id=1",
            (today, day_start, peak),
        )
        return db.execute("SELECT * FROM account WHERE id=1").fetchone()

    def _exposure(self, db):
        exposure = sum(
            self._stored_number(p["mark_price"], "position mark")
            * self._stored_number(p["quantity"], "position quantity")
            for p in self._positions(db)
        )
        if not math.isfinite(exposure):
            raise ValueError("calculated portfolio exposure is invalid")
        return exposure

    def _event(self, db, event, details):
        db.execute(
            "INSERT INTO events(timestamp,event,details) VALUES(?,?,?)",
            (time.time(), event, json.dumps(details, sort_keys=True))
        )

    def snapshot(self):
        with self._db() as db:
            db.execute("BEGIN")
            positions = self._positions(db)
            equity = self._equity(db)
            exposure = self._exposure(db)
            account = self._refresh_account_markers(db, equity)
            peak = float(account["peak_equity"])

            realised = db.execute(
                "SELECT COALESCE(SUM(net_pnl),0) AS pnl FROM trades"
            ).fetchone()["pnl"]
            trades = db.execute(
                "SELECT net_pnl,strategy FROM trades ORDER BY id"
            ).fetchall()
            performance = self._performance(trades)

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
                "daily_pnl": equity - float(account["day_start_equity"]),
                "gross_exposure": exposure,
                "exposure_pct": exposure / equity * 100 if equity > 0 else None,
                "open_positions": [dict(p) for p in positions],
                "position_count": len(positions),
                "performance": performance,
                "mode": "PAPER",
                "live_orders_enabled": False
            }

    @staticmethod
    def _performance(trades):
        values = [float(trade["net_pnl"]) for trade in trades]

        def summarize(pnls):
            wins = [pnl for pnl in pnls if pnl > 0]
            losses = [pnl for pnl in pnls if pnl < 0]
            gross_wins = sum(wins)
            gross_losses = abs(sum(losses))
            return {
                "trade_count": len(pnls),
                "win_rate": len(wins) / len(pnls) * 100 if pnls else 0.0,
                "profit_factor": (
                    gross_wins / gross_losses if gross_losses else None
                ),
                "net_pnl": sum(pnls),
                "average_winner": (
                    gross_wins / len(wins) if wins else 0.0
                ),
                "average_loser": (
                    sum(losses) / len(losses) if losses else 0.0
                ),
                "expectancy": sum(pnls) / len(pnls) if pnls else 0.0,
            }

        by_strategy = {}
        for trade in trades:
            by_strategy.setdefault(trade["strategy"], []).append(
                float(trade["net_pnl"])
            )
        return {
            **summarize(values),
            "by_strategy": {
                name: summarize(pnls)
                for name, pnls in sorted(by_strategy.items())
            },
        }

    def open_position(self, symbol, side, price, stop_distance,
                      strategy="ensemble", target_r=2.0,
                      require_running=False):
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol required")
        if not isinstance(require_running, bool):
            raise ValueError("require_running must be boolean")
        if side not in {"buy", "sell"}:
            raise ValueError("side must be buy or sell")
        self._positive(price, "price")
        self._positive(stop_distance, "stop_distance")
        self._positive(target_r, "target_r")

        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if require_running:
                operating = db.execute(
                    "SELECT desired_state FROM operating_state WHERE id=1"
                ).fetchone()
                if operating["desired_state"] != "RUNNING":
                    return {
                        "opened": False,
                        "reason": "new entries disabled by operating state",
                    }
            account = db.execute(
                "SELECT * FROM account WHERE id=1"
            ).fetchone()

            today = datetime.now(UTC).date().isoformat()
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
            account = self._refresh_account_markers(db, equity)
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
            self._refresh_account_markers(db, self._equity(db))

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

    def operating_state(self):
        with self._db() as db:
            row = db.execute(
                "SELECT desired_state,status,updated_at "
                "FROM operating_state WHERE id=1"
            ).fetchone()
            return dict(row)

    def request_operating_state(self, desired_state):
        if desired_state not in {"RUNNING", "STOPPED"}:
            raise ValueError("desired state must be RUNNING or STOPPED")

        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if desired_state == "RUNNING":
                status = "STARTING"
                event = "START_REQUESTED"
            else:
                status = (
                    "STOPPING"
                    if self._positions(db)
                    else "STOPPED"
                )
                event = "STOP_REQUESTED"

            db.execute("""
                UPDATE operating_state
                SET desired_state=?,status=?,updated_at=?
                WHERE id=1
            """, (desired_state, status, time.time()))
            self._event(db, event, {
                "desired_state": desired_state,
                "status": status,
                "open_positions": len(self._positions(db)),
            })

        return self.operating_state()

    def disarm_on_engine_start(self):
        """Disarm without liquidating positions, while honoring a pending STOP."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT desired_state,status FROM operating_state WHERE id=1"
            ).fetchone()
            status = "STOPPING" if row["status"] == "STOPPING" else "STOPPED"
            db.execute(
                "UPDATE operating_state SET desired_state='STOPPED',status=?,"
                "updated_at=? WHERE id=1",
                (status, time.time()),
            )
            self._event(db, "ENGINE_RESTART_DISARMED", {"status": status})
        return self.operating_state()

    def set_operating_status(self, status):
        if status not in {"STARTING", "RUNNING", "STOPPING", "STOPPED", "ERROR"}:
            raise ValueError("invalid operating status")

        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT desired_state,status,updated_at "
                "FROM operating_state WHERE id=1"
            ).fetchone()
            if row["desired_state"] == "STOPPED" and status in {"STARTING", "RUNNING"}:
                raise RuntimeError("cannot run while desired state is STOPPED")
            if row["desired_state"] == "RUNNING" and status in {"STOPPING", "STOPPED"}:
                raise RuntimeError("cannot stop while desired state is RUNNING")
            if row["status"] == status:
                return dict(row)
            db.execute(
                "UPDATE operating_state SET status=?,updated_at=? WHERE id=1",
                (status, time.time())
            )
            self._event(db, "ENGINE_STATUS_CHANGED", {
                "desired_state": row["desired_state"],
                "status": status,
            })

        return self.operating_state()

    def complete_stop_if_flat(self):
        """Complete a pending STOP only if it is still requested and flat."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT desired_state,status FROM operating_state WHERE id=1"
            ).fetchone()
            if (row["desired_state"] != "STOPPED" or row["status"] != "STOPPING"
                    or self._positions(db)):
                return False
            db.execute(
                "UPDATE operating_state SET status='STOPPED',updated_at=? WHERE id=1",
                (time.time(),),
            )
            self._event(db, "ENGINE_STATUS_CHANGED", {
                "desired_state": "STOPPED", "status": "STOPPED",
            })
            return True

    def record_engine_health(
        self, status, market_data="NOT_OBSERVED", *,
        scan_completed=False, error_type=None,
    ):
        if status not in {"STARTING", "RUNNING", "STOPPING", "STOPPED", "ERROR"}:
            raise ValueError("invalid engine health status")
        if market_data not in {
            "NOT_OBSERVED", "HEALTHY", "DEGRADED", "UNAVAILABLE"
        }:
            raise ValueError("invalid market data health")
        if not isinstance(scan_completed, bool):
            raise ValueError("scan_completed must be boolean")
        if error_type is not None and (
            not isinstance(error_type, str) or not error_type
        ):
            raise ValueError("error_type must be a non-empty string or None")

        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                UPDATE engine_health
                SET status=?,
                    market_data=?,
                    last_heartbeat=?,
                    last_scan_at=CASE WHEN ? THEN ? ELSE last_scan_at END,
                    scan_count=scan_count + ?,
                    last_error_type=?
                WHERE id=1
            """, (
                status, market_data, now, int(scan_completed), now,
                int(scan_completed), error_type,
            ))

    def heartbeat_engine(self):
        with self._db() as db:
            db.execute(
                "UPDATE engine_health SET last_heartbeat=? WHERE id=1",
                (time.time(),),
            )

    def engine_health(self, stale_after=180.0):
        if (
            isinstance(stale_after, bool)
            or not isinstance(stale_after, (int, float))
            or not math.isfinite(stale_after)
            or stale_after <= 0
        ):
            raise ValueError("stale_after must be positive and finite")

        with self._db() as db:
            row = db.execute(
                "SELECT * FROM engine_health WHERE id=1"
            ).fetchone()
        if row is None:
            raise ValueError("engine health record is missing")

        health = dict(row)
        heartbeat = health["last_heartbeat"]
        age = None if heartbeat is None else max(0.0, time.time() - heartbeat)
        health["heartbeat_age_seconds"] = age
        health["reported_status"] = health["status"]
        if health["status"] in {"STARTING", "RUNNING"} and (
            age is None or age > stale_after
        ):
            health["status"] = "STALE"
        return health
