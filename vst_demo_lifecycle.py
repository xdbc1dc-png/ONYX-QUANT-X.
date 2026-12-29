#!/usr/bin/env python3
"""Controlled, one-entry BingX VST demo lifecycle verification.

This command is never a production trading command. It requires explicit
``--execute`` plus DEMO configuration, refuses to touch pre-existing exchange
state through the acceptance runner, and records success only after the
position, both protections, cleanup, and reconciliation are verified.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from onyx_quantx.bingx_client import VST_BASE_URL
from onyx_quantx.exchange_state import ExchangeStateStore

AUDIT_EVENT = "DEMO_VST_LIFECYCLE_VERIFIED"


def run_demo_acceptance(*args, **kwargs):
    """Load the existing gateway-backed runner only when execution is allowed."""
    from onyx_quantx.bingx_acceptance import run_demo_acceptance as runner

    return runner(*args, **kwargs)


def _require_demo_environment():
    required = {
        "TRADING_MODE": "DEMO",
        "LIVE_TRADING_ENABLED": "false",
        "BINGX_DEMO_MODE": "true",
    }
    for name, expected in required.items():
        if os.getenv(name, "").strip().upper() != expected.upper():
            raise RuntimeError(f"{name}={expected} is required")
    if os.getenv("BINGX_BASE_URL", "").strip() != VST_BASE_URL:
        raise RuntimeError("BINGX_BASE_URL must be the official BingX VST URL")
    if os.getenv("DEMO_TRADING_ENABLED", "").strip().lower() != "true":
        raise RuntimeError("DEMO_TRADING_ENABLED=true is required")
    if not os.getenv("BINGX_API_KEY", "").strip() or not os.getenv("BINGX_API_SECRET", "").strip():
        raise RuntimeError("BingX demo credentials are missing")


def _verified_report(report):
    side = report.get("side_lifecycles", {}).get("LONG", {})
    steps = report.get("steps", {})
    return all(
        (
            report.get("overall") not in {"FAIL", "BLOCKED", "BLOCKED_READ_ONLY"},
            steps.get("account_reconciliation", {}).get("status") == "PASS",
            side.get("actual_fills", {}).get("status") == "PASS",
            side.get("exchange_protection_readback", {}).get("status") == "PASS",
            side.get("stop_loss", {}).get("status") == "PASS",
            side.get("take_profit", {}).get("status") == "PASS",
            side.get("position_closure", {}).get("status") == "PASS",
        )
    )


def run_demo_lifecycle(*, execute=False, symbol="BTC-USDT", quantity=None,
                       timeout=60, _client=None, _gateway=None,
                       _state=None):
    """Run or safely refuse the controlled VST lifecycle; never production."""
    _require_demo_environment()
    state = _state or ExchangeStateStore(os.getenv("ONYX_DB_PATH", "data/onyx.db"))
    prior = state.latest_audit_event(AUDIT_EVENT, symbol=symbol)
    if prior and state.demo_lifecycle_verified():
        return {
            "environment": "DEMO_VST", "execute": bool(execute), "symbol": symbol,
            "overall": "PASS", "idempotent": True,
            "audit_event_id": prior["event_id"], "verified_at": prior["occurred_at"],
        }
    if not execute:
        return {
            "environment": "DEMO_VST", "execute": False, "symbol": symbol,
            "overall": "BLOCKED_READ_ONLY",
            "reason": "pass --execute for the explicitly authorized minimal VST entry",
        }
    if quantity is None:
        raise ValueError("--quantity is required for lifecycle verification")

    report = run_demo_acceptance(
        execute=True, symbol=symbol, quantity=quantity, timeout=timeout,
        directions=("LONG",), _client=_client, _gateway=_gateway,
    )
    if not _verified_report(report):
        return report

    audit_details = {
        "verified": True,
        "environment": "DEMO_VST",
        "trading_mode": "DEMO",
        "live_trading_enabled": False,
        "bingx_demo_mode": True,
        "entry_fill_verified": True,
        "stop_loss_verified": True,
        "take_profit_verified": True,
        "flat_after_cleanup": True,
        "reconciled": True,
        "direction": "LONG",
        "quantity": str(quantity),
        "source": "vst_demo_lifecycle",
    }
    state.record_audit_event(AUDIT_EVENT, symbol=symbol, details=audit_details)
    report["overall"] = "PASS"
    report["audit_event"] = AUDIT_EVENT
    report["audit_recorded"] = True
    return report


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--symbol", default="BTC-USDT")
    parser.add_argument("--quantity", required=False)
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        report = run_demo_lifecycle(
            execute=args.execute, symbol=args.symbol, quantity=args.quantity,
            timeout=args.timeout,
        )
        code = 0 if report.get("overall") in {"PASS", "BLOCKED_READ_ONLY"} else 1
    except (RuntimeError, ValueError) as exc:
        report = {"environment": "DEMO_VST", "overall": "BLOCKED",
                  "reason": type(exc).__name__, "finished_at": time.time()}
        code = 78
    encoded = json.dumps(report, indent=2, sort_keys=True, default=str)
    if args.output:
        args.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
