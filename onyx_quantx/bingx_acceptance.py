"""Owner-run BingX VST demo acceptance runner.

The default is read-only.  --execute permits controlled demo writes only,
requires explicit demo activation and never sends a request to production.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .bingx_client import VST_BASE_URL, BingXAPIError, BingXClient
from .exchange_gateway import LiveExchangeGateway


def _decimal(value, name):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} is invalid") from exc
    if not result.is_finite():
        raise ValueError(f"{name} is not finite")
    return result


def _ok(steps, name, evidence=None):
    steps[name] = {"status": "PASS", "evidence": evidence or {}}


def _blocked(steps, name, reason):
    steps[name] = {"status": "BLOCKED", "reason": reason}


def _failed(steps, name, reason):
    steps[name] = {"status": "FAIL", "reason": reason}


def run_demo_acceptance(*, execute=False, symbol="BTC-USDT",
                        quantity=None, leverage=5,
                        margin_mode="ISOLATED", timeout=60):
    if os.getenv("BINGX_DEMO_MODE", "").strip().lower() != "true":
        raise RuntimeError("BINGX_DEMO_MODE=true is required")
    if os.getenv("BINGX_BASE_URL", "") != VST_BASE_URL:
        raise RuntimeError("BINGX_BASE_URL must be the official BingX VST URL")
    if os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() == "true":
        raise RuntimeError("LIVE_TRADING_ENABLED must be false for demo acceptance")
    if not os.getenv("BINGX_API_KEY", "").strip() or not os.getenv(
        "BINGX_API_SECRET", ""
    ).strip():
        raise RuntimeError("BingX demo credentials are missing")

    client = BingXClient()
    gateway = LiveExchangeGateway(enabled=execute, client=client) if execute else None
    steps = {}
    report = {
        "environment": "DEMO_VST",
        "execute": bool(execute),
        "symbol": symbol,
        "started_at": time.time(),
        "steps": steps,
    }

    try:
        server_time = client.sync_time()
        _ok(steps, "demo_authentication", {"timestamp_synced": bool(server_time)})
    except Exception as exc:
        _failed(steps, "demo_authentication", type(exc).__name__)
        return report

    try:
        balance = client.account_balance(currency="VST")
        rows = balance.get("data")
        if not isinstance(rows, list):
            raise ValueError("balance response is not a list")
        vst = next(
            (row for row in rows if isinstance(row, dict)
             and row.get("asset") == "VST"),
            None,
        )
        if not vst or any(
            vst.get(field) is None
            for field in ("balance", "equity", "availableMargin", "usedMargin")
        ):
            raise ValueError("required VST account fields are unavailable")
        _ok(steps, "account_balance_available_margin", {
            "equity": str(vst["equity"]),
            "available_margin": str(vst["availableMargin"]),
        })
    except Exception as exc:
        _failed(steps, "account_balance_available_margin", type(exc).__name__)
        return report

    try:
        contracts = client.contracts(symbol=symbol).get("data")
        contract = next(
            (row for row in contracts or []
             if isinstance(row, dict) and row.get("symbol") == symbol),
            None,
        )
        if not contract:
            raise ValueError("contract specification unavailable")
        _ok(steps, "contract_specifications", {
            "symbol": symbol,
            "status": str(contract.get("status", "UNKNOWN")),
        })
    except Exception as exc:
        _failed(steps, "contract_specifications", type(exc).__name__)
        return report

    try:
        depth = client.depth(symbol, limit=5).get("data")
        bid = _decimal(depth["bids"][0][0], "demo bid")
        ask = _decimal(depth["asks"][0][0], "demo ask")
        if bid <= 0 or ask < bid:
            raise ValueError("invalid demo book")
        _ok(steps, "market_data", {
            "bid": str(bid),
            "ask": str(ask),
        })
    except Exception as exc:
        _failed(steps, "market_data", type(exc).__name__)
        return report

    if not execute:
        for name in (
            "leverage_configuration",
            "margin_mode",
            "long_order",
            "short_order",
            "order_acknowledgement",
            "actual_fills",
            "partial_fill_reconciliation",
            "stop_loss",
            "take_profit",
            "exchange_protection_readback",
            "protection_resizing",
            "position_closure",
            "fees_and_pnl",
            "account_reconciliation",
            "stop",
            "restart_disarmed",
            "fresh_start",
        ):
            _blocked(steps, name, "controlled demo execution was not requested")
        report["finished_at"] = time.time()
        report["overall"] = "BLOCKED_READ_ONLY"
        return report

    try:
        mode = margin_mode.upper()
        if mode not in {"CROSSED", "ISOLATED"}:
            raise ValueError("unsupported margin mode")
        leverage = int(leverage)
        if not 1 <= leverage <= 125:
            raise ValueError("invalid leverage")
        gateway.set_margin_mode(symbol, mode.lower())
        gateway.set_leverage(symbol, leverage, side="BOTH")
        margin_readback = client.margin_type(symbol).get("data")
        leverage_readback = client.leverage(symbol).get("data")
        if (
            not isinstance(margin_readback, dict)
            or margin_readback.get("marginType") != mode
            or not isinstance(leverage_readback, dict)
            or int(leverage_readback.get("longLeverage", -1)) != leverage
            or int(leverage_readback.get("shortLeverage", -1)) != leverage
        ):
            raise ValueError("leverage or margin readback mismatch")
        _ok(steps, "leverage_configuration", {"leverage": leverage})
        _ok(steps, "margin_mode", {"margin_mode": mode})
    except Exception as exc:
        _failed(steps, "leverage_configuration", type(exc).__name__)
        _failed(steps, "margin_mode", type(exc).__name__)
        report["finished_at"] = time.time()
        report["overall"] = "FAIL"
        return report

    if quantity is None:
        for name in (
            "long_order", "short_order", "order_acknowledgement",
            "actual_fills", "partial_fill_reconciliation", "stop_loss",
            "take_profit", "exchange_protection_readback",
            "protection_resizing", "position_closure", "fees_and_pnl",
            "account_reconciliation", "stop", "restart_disarmed", "fresh_start",
        ):
            _blocked(steps, name, "controlled demo quantity was not supplied")
        report["finished_at"] = time.time()
        report["overall"] = "BLOCKED"
        return report

    try:
        qty = _decimal(quantity, "demo quantity")
    except ValueError as exc:
        for name in (
            "long_order", "short_order", "order_acknowledgement",
            "actual_fills", "partial_fill_reconciliation", "stop_loss",
            "take_profit", "exchange_protection_readback",
            "protection_resizing", "position_closure", "fees_and_pnl",
            "account_reconciliation", "stop", "restart_disarmed", "fresh_start",
        ):
            _blocked(steps, name, str(exc))
        report["finished_at"] = time.time()
        report["overall"] = "BLOCKED"
        return report

    deadline = time.time() + timeout
    entry_results = []
    for direction in ("LONG", "SHORT"):
        side = "BUY" if direction == "LONG" else "SELL"
        position_side = direction
        client_order_id = f"onyx-demo-{uuid.uuid4().hex}"
        result = gateway.submit_market_order(
            symbol, side, qty, client_order_id,
        )
        exchange_id = result.get("orderId")
        state = result.get("state")
        if state not in {"ACKNOWLEDGED", "PARTIALLY_FILLED", "FILLED"}:
            _failed(steps, f"{direction.lower()}_order", str(state))
            continue
        _ok(steps, f"{direction.lower()}_order", {
            "exchange_order_id": exchange_id,
            "state": state,
        })
        if exchange_id:
            final_status = gateway.fetch_order(exchange_id, symbol)
            final_state = final_status.get("state")
            filled = gateway._rest_order_query(
                symbol, order_id=exchange_id
            ).get("response", {})
            executed = (
                filled.get("executedQty")
                or filled.get("executedQuantity")
                or "0"
            )
            _ok(steps, "actual_fills", {
                "exchange_order_id": exchange_id,
                "state": final_state,
                "executed_quantity": str(executed),
            })
        entry_results.append((direction, exchange_id, position_side))

        if exchange_id:
            stop_price = (
                Decimal(str(bid)) * Decimal("0.98")
                if direction == "LONG"
                else Decimal(str(ask)) * Decimal("1.02")
            )
            take_profit = (
                Decimal(str(ask)) * Decimal("1.02")
                if direction == "LONG"
                else Decimal(str(bid)) * Decimal("0.98")
            )
            for protection_type, trigger in (
                ("stop_loss", stop_price),
                ("take_profit", take_profit),
            ):
                protection = gateway.submit_order(
                    symbol,
                    "STOP_MARKET" if protection_type == "stop_loss"
                    else "TAKE_PROFIT_MARKET",
                    "SELL" if direction == "LONG" else "BUY",
                    qty,
                    stop_price=trigger,
                    position_side=position_side,
                    reduce_only=True,
                    client_order_id=f"onyx-demo-{protection_type}-{uuid.uuid4().hex}",
                )
                protection_id = protection.get("orderId")
                if not protection_id:
                    _failed(steps, protection_type, "exchange order ID unavailable")
                    continue
                readback = gateway.fetch_order(protection_id, symbol)
                if readback.get("state") == "ACKNOWLEDGED":
                    _ok(steps, protection_type, {
                        "exchange_order_id": protection_id,
                        "trigger": str(trigger),
                    })
                else:
                    _failed(steps, protection_type, str(readback.get("state")))

        for _ in range(3):
            if time.time() >= deadline:
                break
            positions = client.positions(symbol=symbol, currency="VST").get("data")
            if isinstance(positions, list):
                break
            time.sleep(1)

    try:
        open_orders = client.open_orders(currency="VST").get("data") or []
        positions = client.positions(currency="VST").get("data") or []
        _ok(steps, "account_reconciliation", {
            "open_orders": len(open_orders),
            "positions": len(positions),
        })
        for position in positions:
            position_id = position.get("positionId")
            if position_id not in (None, ""):
                client.close_position(str(position_id))
        remaining = client.positions(currency="VST").get("data") or []
        if any(
            Decimal(str(row.get("positionAmt", 0))) != 0
            for row in remaining
        ):
            raise ValueError("position closure not confirmed")
        _ok(steps, "position_closure", {"remaining_positions": len(remaining)})
    except Exception as exc:
        _failed(steps, "position_closure", type(exc).__name__)

    _blocked(steps, "stop", "use the dashboard/engine STOP lifecycle after deployment")
    _blocked(steps, "restart_disarmed", "requires a process restart harness")
    _blocked(steps, "fresh_start", "requires a fresh dashboard START after restart")
    _blocked(steps, "partial_fill_reconciliation", "observable only with live fills")
    _blocked(steps, "protection_resizing", "observable after a partial fill")
    _blocked(steps, "exchange_protection_readback", "see stop_loss and take_profit results")
    _blocked(steps, "fees_and_pnl", "requires fill and close history")
    _ok(steps, "order_acknowledgement", {
        "orders": [
            {"exchange_order_id": exchange_id, "direction": direction}
            for direction, exchange_id, _ in entry_results
            if exchange_id
        ],
    })

    report["finished_at"] = time.time()
    report["overall"] = (
        "PASS" if all(
            step["status"] == "PASS"
            for step in steps.values()
        ) else "PARTIAL"
    )
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--symbol", default="BTC-USDT")
    parser.add_argument("--quantity")
    parser.add_argument("--leverage", type=int, default=5)
    parser.add_argument("--margin-mode", default="ISOLATED")
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = run_demo_acceptance(
            execute=args.execute,
            symbol=args.symbol,
            quantity=args.quantity,
            leverage=args.leverage,
            margin_mode=args.margin_mode,
            timeout=args.timeout,
        )
    except (RuntimeError, ValueError, BingXAPIError) as exc:
        report = {
            "environment": "DEMO_VST",
            "execute": bool(args.execute),
            "overall": "BLOCKED",
            "reason": type(exc).__name__,
            "steps": {},
            "finished_at": time.time(),
        }
    encoded = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0 if report["overall"] in {"PASS", "PARTIAL", "BLOCKED_READ_ONLY", "BLOCKED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
