#!/usr/bin/env python3
"""Verify, snapshot and migrate the existing paper database without resetting it."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path

REQUIRED = {
    "account": {"id", "currency", "cash", "initial_cash", "peak_equity",
                "day_start_equity", "day_key", "created_at"},
    "positions": {"id", "symbol", "side", "quantity", "entry_price",
                  "entry_notional", "entry_fee", "stop_price", "target_price",
                  "mark_price", "opened_at", "strategy"},
    "trades": {"id", "symbol", "side", "quantity", "entry_price", "exit_price",
               "gross_pnl", "entry_fee", "exit_fee", "net_pnl", "strategy",
               "opened_at", "closed_at", "reason"},
    "events": {"id", "timestamp", "event", "details"},
}


def connect_existing(path: Path) -> sqlite3.Connection:
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"database must be an existing regular file: {path}")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)


def validate(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity check failed")
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    for table, expected in REQUIRED.items():
        if table not in tables:
            raise ValueError(f"required v0.5 table missing: {table}")
        columns = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
        if not expected.issubset(columns):
            raise ValueError(f"required v0.5 columns missing: {table}")
    if db.execute("SELECT count(*) FROM account WHERE id=1").fetchone()[0] != 1:
        raise ValueError("existing account record is missing")


def inventory(db: sqlite3.Connection) -> dict:
    result = {}
    for name, sql in db.execute(
        "SELECT name, sql FROM sqlite_master "
        "WHERE type='table' AND (name NOT LIKE 'sqlite_%' OR name='sqlite_sequence') "
        "ORDER BY name"
    ):
        quoted = '"' + name.replace('"', '""') + '"'
        hashes = []
        # SQLite does not bind identifiers; embedded quotes are escaped above.
        for row in db.execute(f"SELECT * FROM {quoted}"):  # nosec B608
            values = [
                {"blob": value.hex()} if isinstance(value, bytes) else value
                for value in row
            ]
            encoded = json.dumps(values, ensure_ascii=True, separators=(",", ":"))
            hashes.append(hashlib.sha256(encoded.encode()).hexdigest())
        result[name] = (sql, sorted(hashes))
    return result


def snapshot(source: Path, destination: Path) -> None:
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"snapshot already exists: {destination}")
    if not destination.parent.is_dir():
        raise ValueError("snapshot directory does not exist")
    fd, temporary = tempfile.mkstemp(prefix=".onyx-snapshot-", dir=destination.parent)
    os.close(fd)
    temp = Path(temporary)
    try:
        with connect_existing(source) as src:
            src.execute("BEGIN")
            validate(src)
            before = inventory(src)
            with sqlite3.connect(temp) as dst:
                src.backup(dst)
                validate(dst)
                if inventory(dst) != before:
                    raise ValueError("snapshot differs from source")
            src.rollback()
        os.chmod(temp, 0o600)
        # Hard linking fails instead of overwriting if a destination appeared.
        os.link(temp, destination)
    finally:
        temp.unlink(missing_ok=True)


def migrate(source: Path, destination: Path) -> None:
    snapshot(source, destination)
    try:
        with connect_existing(source) as original:
            validate(original)
            before = inventory(original)
        from onyx_quantx.exchange_state import ExchangeStateStore
        from onyx_quantx.paper import PaperBroker

        PaperBroker(db_path=destination)
        ExchangeStateStore(destination)
        with sqlite3.connect(destination) as db:
            validate(db)
            after = inventory(db)
            for name, contents in before.items():
                if after.get(name) != contents:
                    raise ValueError(f"migration changed existing table: {name}")
            # Move WAL contents into the standalone migration candidate.
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 0:
                raise ValueError("migration checkpoint failed")
    except Exception:
        # Preserve the source and verified backup; only discard our candidate.
        destination.unlink(missing_ok=True)
        for suffix in ("-wal", "-shm"):
            Path(str(destination) + suffix).unlink(missing_ok=True)
        raise


def compare(source: Path, backup: Path) -> None:
    with connect_existing(source) as src, connect_existing(backup) as dst:
        src.execute("BEGIN")
        dst.execute("BEGIN")
        validate(src)
        validate(dst)
        if inventory(src) != inventory(dst):
            raise ValueError("source changed after backup; refusing cutover")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("backup", "migrate", "verify", "compare"))
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path, nargs="?")
    args = parser.parse_args()
    if args.operation == "verify":
        with connect_existing(args.source) as db:
            validate(db)
    elif args.destination is None:
        parser.error("destination is required")
    elif args.operation == "backup":
        snapshot(args.source, args.destination)
    elif args.operation == "migrate":
        migrate(args.source, args.destination)
    else:
        compare(args.source, args.destination)


if __name__ == "__main__":
    main()
