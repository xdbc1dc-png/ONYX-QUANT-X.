"""Persistent BingX order, fill, position and funding reconciliation state."""
from __future__ import annotations

import json
import sqlite3
import time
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
            """)

    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def create_order(self, client_order_id, symbol, side, order_type,
                     quantity, price=None):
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
                (client_order_id, symbol, side, order_type, quantity,
                 price, now, now),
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
