"""Persistent BingX order, fill, position and funding reconciliation state."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
import uuid
from pathlib import Path

ORDER_STATES = {
    "CREATED", "VALIDATED", "SUBMITTED", "ACKNOWLEDGED",
    "PARTIALLY_FILLED", "FILLED", "CANCEL_REQUESTED",
    "CANCELLED", "REJECTED", "EXPIRED", "UNKNOWN",
}


class ExchangeStateStore:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS exchange_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_order_id TEXT NOT NULL UNIQUE,
                    exchange_order_id TEXT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    price REAL,
                    state TEXT NOT NULL
                        CHECK(state IN (
                            'CREATED','VALIDATED','SUBMITTED','ACKNOWLEDGED',
                            'PARTIALLY_FILLED','FILLED','CANCEL_REQUESTED',
                            'CANCELLED','REJECTED','EXPIRED','UNKNOWN'
                        )),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    raw_response TEXT
                );

                CREATE TABLE IF NOT EXISTS exchange_fills (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_order_id TEXT,
                    exchange_order_id TEXT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    price REAL NOT NULL,
                    fee REAL NOT NULL,
                    fee_currency TEXT,
                    timestamp REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS exchange_positions (
                    symbol TEXT PRIMARY KEY,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    mark_price REAL NOT NULL,
                    notional REAL NOT NULL,
                    initial_margin REAL NOT NULL,
                    maintenance_margin REAL NOT NULL,
                    unrealised_pnl REAL NOT NULL,
                    leverage REAL NOT NULL,
                    margin_mode TEXT NOT NULL,
                    liquidation_price REAL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS exchange_funding (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    payment REAL NOT NULL,
                    timestamp REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_account_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sampled_at REAL NOT NULL,
                    asset TEXT NOT NULL,
                    wallet_balance REAL NOT NULL,
                    equity REAL NOT NULL,
                    available_margin REAL NOT NULL,
                    used_margin REAL NOT NULL,
                    frozen_margin REAL NOT NULL,
                    unrealized_pnl REAL NOT NULL,
                    realized_pnl REAL NOT NULL,
                    short_uid TEXT,
                    raw_response TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_positions (
                    position_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    position_side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    available_quantity REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    mark_price REAL,
                    liquidation_price REAL,
                    leverage REAL NOT NULL,
                    margin_mode TEXT NOT NULL,
                    initial_margin REAL NOT NULL,
                    unrealized_pnl REAL NOT NULL,
                    realized_pnl REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    raw_response TEXT NOT NULL,
                    PRIMARY KEY(position_id, position_side)
                );

                CREATE TABLE IF NOT EXISTS live_open_orders (
                    exchange_order_id TEXT PRIMARY KEY,
                    client_order_id TEXT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    position_side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    executed_quantity REAL NOT NULL,
                    price REAL NOT NULL,
                    status TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    raw_response TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_income_ledger (
                    transaction_id TEXT PRIMARY KEY,
                    symbol TEXT,
                    category TEXT NOT NULL CHECK(
                        category IN ('FUNDING_FEE','TRADING_FEE','REALIZED_PNL','OTHER')
                    ),
                    income_type TEXT NOT NULL,
                    amount REAL NOT NULL,
                    asset TEXT NOT NULL,
                    occurred_at REAL NOT NULL,
                    trade_id TEXT,
                    raw_response TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_operating_control (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    desired_state TEXT NOT NULL
                        CHECK(desired_state IN ('RUNNING','STOPPED')),
                    status TEXT NOT NULL,
                    emergency_halt INTEGER NOT NULL DEFAULT 0
                        CHECK(emergency_halt IN (0,1)),
                    halt_reason TEXT,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_engine_health (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    status TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    market_data TEXT NOT NULL,
                    last_reconciliation REAL,
                    last_market_scan REAL,
                    heartbeat REAL NOT NULL,
                    error_type TEXT
                );

                CREATE TABLE IF NOT EXISTS live_order_intents (
                    client_order_id TEXT PRIMARY KEY,
                    strategy TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    position_side TEXT NOT NULL,
                    side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    stop_price REAL NOT NULL,
                    take_profit_price REAL NOT NULL,
                    created_at REAL NOT NULL,
                    raw_intent TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_execution_ledger (
                    execution_id TEXT PRIMARY KEY,
                    client_order_id TEXT,
                    exchange_order_id TEXT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    price REAL NOT NULL,
                    commission REAL NOT NULL,
                    commission_asset TEXT,
                    realized_pnl REAL NOT NULL,
                    occurred_at REAL NOT NULL,
                    raw_response TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_exchange_events (
                    event_key TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    occurred_at REAL NOT NULL,
                    raw_response TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_protection_orders (
                    exchange_order_id TEXT PRIMARY KEY,
                    client_order_id TEXT,
                    parent_client_order_id TEXT,
                    symbol TEXT NOT NULL,
                    protection_type TEXT NOT NULL
                        CHECK(protection_type IN ('STOP_LOSS','TAKE_PROFIT')),
                    side TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    trigger_price TEXT NOT NULL,
                    status TEXT NOT NULL,
                    verified INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    raw_response TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_performance_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sampled_at REAL NOT NULL,
                    equity TEXT NOT NULL,
                    available_margin TEXT NOT NULL,
                    realised_pnl TEXT NOT NULL,
                    unrealised_pnl TEXT NOT NULL,
                    fees TEXT NOT NULL,
                    funding TEXT NOT NULL,
                    gross_exposure TEXT NOT NULL,
                    daily_pnl TEXT NOT NULL,
                    drawdown_pct TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_audit_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    symbol TEXT,
                    details TEXT NOT NULL,
                    occurred_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_strategy_signals (
                    signal_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    side TEXT NOT NULL,
                    score REAL,
                    stop_distance TEXT,
                    details TEXT NOT NULL,
                    occurred_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_risk_decisions (
                    decision_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    allowed INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    equity TEXT,
                    available_margin TEXT,
                    reserved_margin TEXT,
                    proposed_notional TEXT,
                    required_margin TEXT,
                    details TEXT NOT NULL,
                    occurred_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at REAL NOT NULL,
                    description TEXT NOT NULL
                );
            """)
            now = time.time()
            db.execute(
                "INSERT OR IGNORE INTO schema_migrations "
                "(version,applied_at,description) VALUES(1,?,?)",
                (now, "initial exchange state and protection schema"),
            )
            db.execute(
                "INSERT OR IGNORE INTO live_operating_control "
                "(singleton,desired_state,status,updated_at) "
                "VALUES(1,'STOPPED','STOPPED',?)",
                (now,),
            )
            db.execute(
                "INSERT OR IGNORE INTO live_engine_health "
                "(singleton,status,exchange,market_data,heartbeat) "
                "VALUES(1,'STOPPED','UNAVAILABLE','NOT_OBSERVED',?)",
                (now,),
            )

    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def create_order(self, client_order_id, symbol, side, order_type,
                     quantity, price=None, *, intent=None, strategy="unknown"):
        if client_order_id.strip() == "":
            raise ValueError("client_order_id is required")
        if side not in {"buy", "sell"}:
            raise ValueError("side must be buy or sell")
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM exchange_orders "
                "WHERE client_order_id=?", (client_order_id,)
            ).fetchone()
            if existing:
                return dict(existing)
            db.execute(
                "INSERT INTO exchange_orders "
                "(client_order_id,symbol,side,order_type,quantity,price,"
                "state,created_at,updated_at,raw_response) "
                "VALUES(?,?,?,?,?,?,'CREATED',?,?,NULL)",
                (
                   client_order_id, symbol, side, order_type, str(quantity),
                   None if price is None else str(price), now, now,
                ),
            )
            if intent is not None:
                db.execute(
                    "INSERT INTO live_order_intents "
                    "(client_order_id,strategy,symbol,position_side,side,"
                    "order_type,quantity,entry_price,stop_price,"
                    "take_profit_price,created_at,raw_intent) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        client_order_id,
                        strategy,
                        symbol,
                        intent["position_side"],
                        side,
                        order_type,
                        str(quantity),
                        str(intent["entry_price"]),
                        str(intent["stop_price"]),
                        str(intent["take_profit_price"]),
                        now,
                        json.dumps(intent, default=str, sort_keys=True),
                    ),
                )
            return dict(db.execute(
                "SELECT * FROM exchange_orders "
                "WHERE client_order_id=?", (client_order_id,)
            ).fetchone())

    def transition(self, client_order_id, state, exchange_order_id=None,
                   raw_response=None):
        if state not in ORDER_STATES:
            raise ValueError("invalid exchange order state")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM exchange_orders "
                "WHERE client_order_id=?", (client_order_id,)
            ).fetchone()
            if row is None:
                raise ValueError("unknown client order id")
            db.execute(
                "UPDATE exchange_orders SET state=?,exchange_order_id=?,"
                "raw_response=?,updated_at=? WHERE client_order_id=?",
                (
                    state,
                    exchange_order_id or row["exchange_order_id"],
                    json.dumps(raw_response, default=str)
                    if raw_response is not None else row["raw_response"],
                    time.time(),
                    client_order_id,
                ),
            )
            return dict(db.execute(
                "SELECT * FROM exchange_orders "
                "WHERE client_order_id=?", (client_order_id,)
            ).fetchone())

    def list_orders(self, limit=100):
        with self._db() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM exchange_orders "
                "ORDER BY created_at DESC LIMIT ?", (limit,)
            )]

    @staticmethod
    def _finite(value, field):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{field} must be numeric") from exc
        if not math.isfinite(number):
            raise ValueError(f"{field} must be finite")
        return number

    def save_account_snapshot(self, account):
        required = (
            "asset", "balance", "equity", "availableMargin", "usedMargin",
            "frozenMargin", "unrealizedProfit", "realizedProfit",
        )
        if any(field not in account for field in required):
            raise ValueError("account snapshot is missing required BingX fields")
        values = {
            "balance": self._finite(account["balance"], "balance"),
            "equity": self._finite(account["equity"], "equity"),
            "available_margin": self._finite(
                account["availableMargin"], "availableMargin"
            ),
            "used_margin": self._finite(account["usedMargin"], "usedMargin"),
            "frozen_margin": self._finite(
                account["frozenMargin"], "frozenMargin"
            ),
            "unrealized_pnl": self._finite(
                account["unrealizedProfit"], "unrealizedProfit"
            ),
            "realized_pnl": self._finite(
                account["realizedProfit"], "realizedProfit"
            ),
        }
        if not isinstance(account["asset"], str) or not account["asset"]:
            raise ValueError("asset is required")
        now = time.time()
        with self._db() as db:
            db.execute(
                "INSERT INTO live_account_snapshots "
                "(sampled_at,asset,wallet_balance,equity,available_margin,"
                "used_margin,frozen_margin,unrealized_pnl,realized_pnl,"
                "short_uid,raw_response) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    now,
                    account["asset"],
                    values["balance"],
                    values["equity"],
                    values["available_margin"],
                    values["used_margin"],
                    values["frozen_margin"],
                    values["unrealized_pnl"],
                    values["realized_pnl"],
                    str(account.get("shortUid", "")),
                    json.dumps(account, default=str, sort_keys=True),
                ),
            )
            return dict(db.execute(
                "SELECT * FROM live_account_snapshots "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone())

    def reconcile_positions(self, positions):
        if not isinstance(positions, list):
            raise ValueError("positions must be a list from BingX")
        normalized = []
        for position in positions:
            required = (
                "symbol", "positionId", "positionSide", "positionAmt",
                "availableAmt", "avgPrice", "leverage", "initialMargin",
                "unrealizedProfit", "realisedProfit", "liquidationPrice",
                "isolated",
            )
            if any(field not in position for field in required):
                raise ValueError("position response is missing required fields")
            normalized.append({
                "position_id": str(position["positionId"]),
                "symbol": str(position["symbol"]),
                "position_side": str(position["positionSide"]).upper(),
                "quantity": self._finite(position["positionAmt"], "positionAmt"),
                "available_quantity": self._finite(
                    position["availableAmt"], "availableAmt"
                ),
                "entry_price": self._finite(position["avgPrice"], "avgPrice"),
                "mark_price": self._finite(
                    position.get("markPrice", position["avgPrice"]), "markPrice"
                ),
                "liquidation_price": self._finite(
                    position["liquidationPrice"], "liquidationPrice"
                ),
                "leverage": self._finite(position["leverage"], "leverage"),
                "margin_mode": (
                    "ISOLATED" if position["isolated"] else "CROSSED"
                ),
                "initial_margin": self._finite(
                    position["initialMargin"], "initialMargin"
                ),
                "unrealized_pnl": self._finite(
                    position["unrealizedProfit"], "unrealizedProfit"
                ),
                "realized_pnl": self._finite(
                    position["realisedProfit"], "realisedProfit"
                ),
                "updated_at": time.time(),
                "raw_response": json.dumps(
                    position, default=str, sort_keys=True
                ),
            })
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM live_positions")
            db.executemany(
                "INSERT INTO live_positions "
                "(position_id,symbol,position_side,quantity,available_quantity,"
                "entry_price,mark_price,liquidation_price,leverage,margin_mode,"
                "initial_margin,unrealized_pnl,realized_pnl,updated_at,"
                "raw_response) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        item["position_id"], item["symbol"],
                        item["position_side"], item["quantity"],
                        item["available_quantity"], item["entry_price"],
                        item["mark_price"], item["liquidation_price"],
                        item["leverage"], item["margin_mode"],
                        item["initial_margin"], item["unrealized_pnl"],
                        item["realized_pnl"], item["updated_at"],
                        item["raw_response"],
                    )
                    for item in normalized
                ],
            )
            return [dict(row) for row in db.execute(
                "SELECT * FROM live_positions ORDER BY symbol, position_side"
            )]

    def reconcile_open_orders(self, orders):
        if not isinstance(orders, list):
            raise ValueError("open orders must be a list from BingX")
        normalized = []
        for order in orders:
            required = (
                "symbol", "side", "positionSide", "type",
                "origQty", "executedQty", "price", "status",
            )
            if any(field not in order for field in required):
                raise ValueError("open order response is missing required fields")
            order_id = order.get("orderID", order.get("orderId"))
            if order_id in (None, ""):
                raise ValueError("BingX open order is missing its order ID")
            normalized.append((
                str(order_id),
                str(order.get("clientOrderId", "")),
                str(order["symbol"]),
                str(order["side"]).upper(),
                str(order["positionSide"]).upper(),
                str(order["type"]).upper(),
                self._finite(order["origQty"], "origQty"),
                self._finite(order["executedQty"], "executedQty"),
                self._finite(order["price"] or 0, "price"),
                str(order["status"]).upper(),
                self._finite(
                    order.get("updateTime", time.time() * 1000), "updateTime"
                ) / 1000,
                json.dumps(order, default=str, sort_keys=True),
            ))
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM live_open_orders")
            db.executemany(
                "INSERT INTO live_open_orders "
                "(exchange_order_id,client_order_id,symbol,side,position_side,"
                "order_type,quantity,executed_quantity,price,status,updated_at,"
                "raw_response) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                normalized,
            )
            return [dict(row) for row in db.execute(
                "SELECT * FROM live_open_orders ORDER BY symbol,position_side"
            )]

    def order_intent(self, client_order_id):
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM live_order_intents WHERE client_order_id=?",
                (client_order_id,),
            ).fetchone()
            return dict(row) if row else None

    def latest_order_intent(self, symbol, position_side):
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM live_order_intents WHERE symbol=? "
                "AND position_side=? ORDER BY created_at DESC LIMIT 1",
                (symbol, position_side),
            ).fetchone()
            return dict(row) if row else None

    def risk_reference_equity(self, now=None):
        now = time.time() if now is None else float(now)
        day_start = now - (now % 86_400)
        with self._db() as db:
            latest = db.execute(
                "SELECT equity FROM live_account_snapshots "
                "ORDER BY sampled_at DESC LIMIT 1"
            ).fetchone()
            if latest is None:
                raise RuntimeError("no verified live equity snapshot is available")
            daily = db.execute(
                "SELECT equity FROM live_account_snapshots "
                "WHERE sampled_at>=? ORDER BY sampled_at ASC LIMIT 1",
                (day_start,),
            ).fetchone()
            peak = db.execute(
                "SELECT MAX(equity) AS peak FROM live_account_snapshots"
            ).fetchone()
            return {
                "equity": str(latest["equity"]),
                "day_start_equity": str(
                    daily["equity"] if daily else latest["equity"]
                ),
                "peak_equity": str(peak["peak"]),
            }

    def record_income(self, entries):
        if not isinstance(entries, list):
            raise ValueError("income records must be a list")
        normalized = []
        for item in entries:
            for field in ("tranId", "incomeType", "income", "asset", "time"):
                if field not in item:
                    raise ValueError(f"income record is missing {field}")
            income_type = str(item["incomeType"])
            category = income_type if income_type in {
                "FUNDING_FEE", "TRADING_FEE", "REALIZED_PNL"
            } else "OTHER"
            normalized.append((
                str(item["tranId"]),
                item.get("symbol"),
                category,
                income_type,
                self._finite(item["income"], "income"),
                str(item["asset"]),
                self._finite(item["time"], "time") / 1000,
                str(item.get("tradeId", "")),
                json.dumps(item, default=str, sort_keys=True),
            ))
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            before = db.total_changes
            db.executemany(
                "INSERT OR IGNORE INTO live_income_ledger "
                "(transaction_id,symbol,category,income_type,amount,asset,"
                "occurred_at,trade_id,raw_response) VALUES(?,?,?,?,?,?,?,?,?)",
                normalized,
            )
            return db.total_changes - before

    def record_fill_history(self, entries):
        if not isinstance(entries, list):
            raise ValueError("fill history must be a list")
        normalized = []
        for item in entries:
            if not isinstance(item, dict):
                raise ValueError("fill history entry must be an object")
            fill_id = (
                item.get("tradeId")
                or item.get("tradeID")
                or item.get("id")
                or item.get("orderId")
            )
            if fill_id in (None, ""):
                raise ValueError("fill history entry is missing its fill ID")
            symbol = item.get("symbol")
            side = item.get("side")
            quantity = item.get("executedQty", item.get("qty", item.get("quantity")))
            price = item.get("price", item.get("avgPrice"))
            if not isinstance(symbol, str) or not isinstance(side, str):
                raise ValueError("fill history entry is missing symbol or side")
            if quantity in (None, "") or price in (None, ""):
                raise ValueError("fill history entry is missing quantity or price")
            occurred_at = item.get(
                "time", item.get("timestamp", item.get("updateTime", time.time() * 1000))
            )
            normalized.append((
                str(fill_id),
                str(item.get("clientOrderId", "")),
                str(item.get("orderId", item.get("orderID", ""))),
                symbol,
                str(side).upper(),
                self._finite(quantity, "fill quantity"),
                self._finite(price, "fill price"),
                self._finite(item.get("commission", item.get("fee", 0)), "fill fee"),
                str(item.get("commissionAsset", item.get("feeAsset", ""))),
                self._finite(item.get("realizedPnl", item.get("realizedProfit", 0)), "realized PnL"),
                self._finite(occurred_at, "fill time") / 1000,
                json.dumps(item, default=str, sort_keys=True),
            ))
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            before = db.total_changes
            db.executemany(
                "INSERT OR IGNORE INTO live_execution_ledger "
                "(execution_id,client_order_id,exchange_order_id,symbol,side,"
                "quantity,price,commission,commission_asset,realized_pnl,"
                "occurred_at,raw_response) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                normalized,
            )
            return db.total_changes - before

    def record_websocket_event(self, event):
        if not isinstance(event, dict) or not isinstance(event.get("e"), str):
            raise ValueError("BingX WebSocket event is malformed")
        serialized = json.dumps(event, default=str, sort_keys=True)
        event_type = event["e"]
        event_key = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        event_time = self._finite(
            event.get("E", event.get("T", time.time() * 1000)),
            "websocket event time",
        ) / 1000
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "INSERT OR IGNORE INTO live_exchange_events "
                "(event_key,event_type,occurred_at,raw_response) VALUES(?,?,?,?)",
                (event_key, event_type, event_time, serialized),
            )
            if cursor.rowcount == 0:
                return False
            order = event.get("o")
            if event_type not in {"TRADE_UPDATE", "ORDER_TRADE_UPDATE"}:
                return True
            if not isinstance(order, dict):
                raise ValueError("BingX order event is malformed")
            required = ("s", "S", "o", "q", "i", "X")
            if any(field not in order for field in required):
                raise ValueError("BingX order event is missing required fields")
            exchange_order_id = str(order["i"])
            client_order_id = str(
                order.get("c") or f"external-{exchange_order_id}"
            ).lower()
            state = {
                "NEW": "ACKNOWLEDGED",
                "PENDING": "ACKNOWLEDGED",
                "PARTIALLY_FILLED": "PARTIALLY_FILLED",
                "FILLED": "FILLED",
                "CANCELED": "CANCELLED",
                "CANCELLED": "CANCELLED",
                "EXPIRED": "EXPIRED",
                "FAILED": "REJECTED",
            }.get(str(order["X"]).upper(), "UNKNOWN")
            existing = db.execute(
                "SELECT id FROM exchange_orders WHERE client_order_id=?",
                (client_order_id,),
            ).fetchone()
            if existing is None:
                db.execute(
                    "INSERT INTO exchange_orders "
                    "(client_order_id,exchange_order_id,symbol,side,order_type,"
                    "quantity,price,state,created_at,updated_at,raw_response) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        client_order_id,
                        exchange_order_id,
                        str(order["s"]),
                        str(order["S"]).lower(),
                        str(order["o"]).lower(),
                        self._finite(order["q"], "order quantity"),
                        self._finite(order.get("p", 0) or 0, "order price"),
                        state,
                        event_time,
                        event_time,
                        serialized,
                    ),
                )
            else:
                db.execute(
                    "UPDATE exchange_orders SET exchange_order_id=?,state=?,"
                    "updated_at=?,raw_response=? WHERE client_order_id=?",
                    (
                        exchange_order_id, state, event_time, serialized,
                        client_order_id,
                    ),
                )
            if str(order.get("x", "")).upper() == "TRADE":
                trade_id = order.get("td")
                if trade_id in (None, ""):
                    raise ValueError("BingX fill event is missing trade ID")
                quantity = self._finite(order.get("l"), "last fill quantity")
                price = self._finite(order.get("L"), "last fill price")
                db.execute(
                    "INSERT OR IGNORE INTO live_execution_ledger "
                    "(execution_id,client_order_id,exchange_order_id,symbol,side,"
                    "quantity,price,commission,commission_asset,realized_pnl,"
                    "occurred_at,raw_response) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        str(trade_id),
                        client_order_id,
                        exchange_order_id,
                        str(order["s"]),
                        str(order["S"]).upper(),
                        quantity,
                        price,
                        self._finite(order.get("n", 0) or 0, "commission"),
                        str(order.get("N", "")),
                        self._finite(order.get("rp", 0) or 0, "realized PnL"),
                        self._finite(order.get("T", event_time * 1000), "fill time")
                        / 1000,
                        serialized,
                    ),
                )
            return True

    def save_protection_order(
        self, exchange_order_id, protection_type, symbol, side,
        quantity, trigger_price, status="ACKNOWLEDGED", *,
        client_order_id=None, parent_client_order_id=None,
        verified=False, raw_response=None,
    ):
        if protection_type not in {"STOP_LOSS", "TAKE_PROFIT"}:
            raise ValueError("invalid protection type")
        if exchange_order_id in (None, ""):
            raise ValueError("protection exchange order ID is required")
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO live_protection_orders "
                "(exchange_order_id,client_order_id,parent_client_order_id,"
                "symbol,protection_type,side,quantity,trigger_price,status,"
                "verified,updated_at,raw_response) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(exchange_order_id) DO UPDATE SET "
                "status=excluded.status,verified=excluded.verified,"
                "quantity=excluded.quantity,trigger_price=excluded.trigger_price,"
                "updated_at=excluded.updated_at,"
                "raw_response=excluded.raw_response",
                (
                    str(exchange_order_id), client_order_id,
                    parent_client_order_id, symbol, protection_type, side,
                    str(quantity), str(trigger_price), status,
                    int(bool(verified)), now,
                    json.dumps(raw_response, default=str)
                    if raw_response is not None else "{}",
                ),
            )

    def invalidate_protection_orders(self):
        with self._db() as db:
            db.execute(
                "UPDATE live_protection_orders SET status='UNKNOWN',"
                "verified=0,updated_at=?",
                (time.time(),),
            )

    def record_performance_snapshot(
        self, equity, available_margin, realised_pnl, unrealised_pnl,
        fees=0, funding=0, gross_exposure=0,
    ):
        values = {
            "equity": str(equity),
            "available_margin": str(available_margin),
            "realised_pnl": str(realised_pnl),
            "unrealised_pnl": str(unrealised_pnl),
            "fees": str(fees),
            "funding": str(funding),
            "gross_exposure": str(gross_exposure),
        }
        now = time.time()
        day_start = now - (now % 86400)
        with self._db() as db:
            first = db.execute(
                "SELECT equity FROM live_account_snapshots "
                "WHERE sampled_at>=? ORDER BY sampled_at ASC LIMIT 1",
                (day_start,),
            ).fetchone()
            peak = db.execute(
                "SELECT MAX(equity) AS peak FROM live_account_snapshots"
            ).fetchone()
            equity_number = self._finite(equity, "performance equity")
            peak_number = float(peak["peak"]) if peak and peak["peak"] is not None else equity_number
            day_number = (
                float(first["equity"]) if first else equity_number
            )
            drawdown = (
                max(0.0, (peak_number - equity_number) / peak_number)
                if peak_number > 0 else 0.0
            )
            db.execute(
                "INSERT INTO live_performance_snapshots "
                "(sampled_at,equity,available_margin,realised_pnl,"
                "unrealised_pnl,fees,funding,gross_exposure,daily_pnl,"
                "drawdown_pct) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    now,
                    values["equity"],
                    values["available_margin"],
                    values["realised_pnl"],
                    values["unrealised_pnl"],
                    values["fees"],
                    values["funding"],
                    values["gross_exposure"],
                    str(equity_number - day_number),
                    str(drawdown),
                ),
            )

    def record_risk_decision(
        self, decision_id, symbol, allowed, reason, *, equity=None,
        available_margin=None, reserved_margin=None,
        proposed_notional=None, required_margin=None, details=None,
    ):
        now = time.time()
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO live_risk_decisions "
                "(decision_id,symbol,allowed,reason,equity,available_margin,"
                "reserved_margin,proposed_notional,required_margin,details,"
                "occurred_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    decision_id, symbol, int(bool(allowed)), reason,
                    None if equity is None else str(equity),
                    None if available_margin is None else str(available_margin),
                    None if reserved_margin is None else str(reserved_margin),
                    None if proposed_notional is None else str(proposed_notional),
                    None if required_margin is None else str(required_margin),
                    json.dumps(details or {}, default=str),
                    now,
                ),
            )

    def record_strategy_signal(
        self, signal_id, symbol, strategy, side, score=None,
        stop_distance=None, details=None,
    ):
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO live_strategy_signals "
                "(signal_id,symbol,strategy,side,score,stop_distance,details,"
                "occurred_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    signal_id,                     symbol, strategy, side,
                    None if score is None else str(score),
                    None if stop_distance is None else str(stop_distance),
                    json.dumps(details or {}, default=str, sort_keys=True),
                    time.time(),
                ),
            )

    def record_audit_event(self, event_type, symbol=None, details=None):
        event_id = uuid.uuid4().hex
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO live_audit_events "
                "(event_id,event_type,symbol,details,occurred_at) "
                "VALUES(?,?,?,?,?)",
                (
                    event_id, event_type, symbol,
                    json.dumps(details or {}, default=str, sort_keys=True),
                    time.time(),
                ),
            )

    def latest_audit_event(self, event_type, symbol=None):
        """Return the newest durable audit event, without exposing secrets."""
        query = (
            "SELECT event_id,event_type,symbol,details,occurred_at "
            "FROM live_audit_events WHERE event_type=?"
        )
        parameters = [event_type]
        if symbol is not None:
            query += " AND symbol=?"
            parameters.append(symbol)
        query += " ORDER BY occurred_at DESC LIMIT 1"
        with self._db() as db:
            row = db.execute(query, parameters).fetchone()
        if row is None:
            return None
        result = dict(row)
        try:
            result["details"] = json.loads(result["details"])
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        return result

    def demo_lifecycle_verified(self):
        """Fail closed unless a complete VST lifecycle was durably audited."""
        event = self.latest_audit_event("DEMO_VST_LIFECYCLE_VERIFIED")
        if not event or event.get("symbol") is None:
            return False
        details = event.get("details")
        return (
            isinstance(details, dict)
            and details.get("verified") is True
            and details.get("environment") == "DEMO_VST"
            and details.get("trading_mode") == "DEMO"
            and details.get("live_trading_enabled") is False
            and details.get("bingx_demo_mode") is True
            and details.get("entry_fill_verified") is True
            and details.get("stop_loss_verified") is True
            and details.get("take_profit_verified") is True
            and details.get("flat_after_cleanup") is True
            and details.get("reconciled") is True
        )

    def request_operating_state(self, desired_state):
        if desired_state not in {"RUNNING", "STOPPED"}:
            raise ValueError("desired state must be RUNNING or STOPPED")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            control = db.execute(
                "SELECT * FROM live_operating_control WHERE singleton=1"
            ).fetchone()
            if control["emergency_halt"] and desired_state == "RUNNING":
                raise RuntimeError("persistent emergency halt is active")
            if desired_state == "RUNNING":
                health = db.execute(
                    "SELECT status,last_reconciliation,heartbeat "
                    "FROM live_engine_health WHERE singleton=1"
                ).fetchone()
                # A healthy engine records STOPPED while idle between starts.
                # Fresh reconciliation + heartbeat are the authoritative
                # readiness checks; requiring READY here made a stopped,
                # reconciled engine impossible to start after its next loop.
                if (
                    health is None
                    or health["status"] not in {"READY", "STOPPED"}
                    or (
                        health["status"] == "STOPPED"
                        and health["last_reconciliation"] is None
                    )
                ):
                    raise RuntimeError(
                        "START refused: exchange readiness is not verified"
                    )
                reconciled_at = health["last_reconciliation"]
                heartbeat = health["heartbeat"]
                now = time.time()
                if (
                    reconciled_at is None
                    or now - float(reconciled_at) > 30
                    or now - float(heartbeat) > 30
                ):
                    raise RuntimeError(
                        "START refused: reconciliation or engine heartbeat is stale"
                    )
            status = "STARTING" if desired_state == "RUNNING" else "STOPPING"
            db.execute(
                "UPDATE live_operating_control SET desired_state=?,status=?,"
                "updated_at=? WHERE singleton=1",
                (desired_state, status, time.time()),
            )
            return dict(db.execute(
                "SELECT * FROM live_operating_control WHERE singleton=1"
            ).fetchone())

    def stop_on_engine_start(self):
        """Require a new START after restart without clearing an emergency halt."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE live_operating_control SET desired_state='STOPPED',"
                "status=CASE WHEN emergency_halt=1 THEN 'HALTED' "
                "WHEN desired_state='RUNNING' THEN 'STOPPING' "
                "ELSE status END, updated_at=? WHERE singleton=1",
                (time.time(),),
            )

    def operating_state(self):
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM live_operating_control WHERE singleton=1"
            ).fetchone()
            return dict(row)

    def set_operating_status(self, status):
        allowed = {
            "AUTH_BLOCKED", "READY", "RUNNING", "STOPPING", "STOPPED",
            "ERROR", "HALTED", "RECONCILING",
        }
        if status not in allowed:
            raise ValueError("invalid live operating status")
        with self._db() as db:
            db.execute(
                "UPDATE live_operating_control SET status=?,updated_at=? "
                "WHERE singleton=1",
                (status, time.time()),
            )

    def set_emergency_halt(self, enabled, reason=None):
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a bool")
        with self._db() as db:
            db.execute(
                "UPDATE live_operating_control SET desired_state='STOPPED',"
                "emergency_halt=?,halt_reason=?,status=?,updated_at=? "
                "WHERE singleton=1",
                (
                    int(enabled),
                    reason if enabled else None,
                    "HALTED" if enabled else "STOPPED",
                    time.time(),
                ),
            )

    def record_engine_health(
        self, status, exchange="UNAVAILABLE", market_data="NOT_OBSERVED",
        *, reconciled=False, scan_completed=False, error_type=None,
    ):
        allowed = {
            "AUTH_BLOCKED", "READY", "RUNNING", "STOPPING", "STOPPED",
            "ERROR", "HALTED", "RECONCILING",
        }
        if status not in allowed:
            raise ValueError("invalid live health status")
        now = time.time()
        with self._db() as db:
            db.execute(
                "UPDATE live_engine_health SET status=?,exchange=?,market_data=?,"
                "last_reconciliation=CASE WHEN ? THEN ? ELSE last_reconciliation END,"
                "last_market_scan=CASE WHEN ? THEN ? ELSE last_market_scan END,"
                "heartbeat=?,error_type=? WHERE singleton=1",
                (
                    status, exchange, market_data, int(reconciled), now,
                    int(scan_completed), now, now, error_type,
                ),
            )

    def engine_health(self):
        with self._db() as db:
            return dict(db.execute(
                "SELECT * FROM live_engine_health WHERE singleton=1"
            ).fetchone())

    def live_snapshot(self):
        with self._db() as db:
            account = db.execute(
                "SELECT * FROM live_account_snapshots "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
            positions = db.execute(
                "SELECT * FROM live_positions ORDER BY symbol,position_side"
            ).fetchall()
            orders = db.execute(
                "SELECT * FROM exchange_orders ORDER BY created_at DESC LIMIT 100"
            ).fetchall()
            open_orders = db.execute(
                "SELECT * FROM live_open_orders "
                "ORDER BY symbol,position_side"
            ).fetchall()
            income = db.execute(
                "SELECT category,amount,asset,occurred_at,symbol "
                "FROM live_income_ledger ORDER BY occurred_at DESC LIMIT 100"
            ).fetchall()
            executions = db.execute(
                "SELECT * FROM live_execution_ledger "
                "ORDER BY occurred_at DESC LIMIT 100"
            ).fetchall()
            protections = db.execute(
                "SELECT * FROM live_protection_orders "
                "WHERE status NOT IN ('CANCELLED','REJECTED','EXPIRED') "
                "ORDER BY updated_at DESC"
            ).fetchall()
            audits = db.execute(
                "SELECT * FROM live_audit_events "
                "ORDER BY occurred_at DESC LIMIT 100"
            ).fetchall()
            risk_decisions = db.execute(
                "SELECT * FROM live_risk_decisions "
                "ORDER BY occurred_at DESC LIMIT 100"
            ).fetchall()
            strategy_signals = db.execute(
                "SELECT * FROM live_strategy_signals "
                "ORDER BY occurred_at DESC LIMIT 100"
            ).fetchall()
            performance = db.execute(
                "SELECT * FROM live_performance_snapshots "
                "ORDER BY sampled_at DESC LIMIT 100"
            ).fetchall()
            return {
                "account": dict(account) if account else None,
                "positions": [dict(row) for row in positions],
                "orders": [dict(row) for row in orders],
                "open_orders": [dict(row) for row in open_orders],
                "income": [dict(row) for row in income],
                "executions": [dict(row) for row in executions],
                "protections": [dict(row) for row in protections],
                "audit_events": [dict(row) for row in audits],
                "risk_decisions": [dict(row) for row in risk_decisions],
                "strategy_signals": [dict(row) for row in strategy_signals],
                "performance": [dict(row) for row in performance],
            }
