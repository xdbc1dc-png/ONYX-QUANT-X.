"""Owner-run BingX VST demo acceptance runner.

Read-only is the default. ``--execute`` permits bounded writes only against the
official VST endpoint, with an explicitly enabled demo account.
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
import uuid
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .bingx_client import VST_BASE_URL, BingXAPIError, BingXClient
from .exchange_gateway import LiveExchangeGateway

TERMINAL_STATES = {"FILLED", "CANCELLED", "REJECTED", "EXPIRED"}


def _decimal(value: Any, name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} is invalid") from exc
    if not result.is_finite():
        raise ValueError(f"{name} is not finite")
    return result


def _mark(steps: dict, name: str, status: str, evidence=None, reason=None):
    step = {"status": status, "timestamp": time.time()}
    if evidence is not None:
        step["evidence"] = evidence
    if reason:
        step["reason"] = reason
    steps[name] = step


def _rows(payload: Any, name: str) -> list[dict]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
        raise ValueError(f"{name} response is invalid")
    return data


def _order_response(order: dict) -> dict:
    response = order.get("response", {})
    return response if isinstance(response, dict) else {}


def _executed_quantity(order: dict) -> Decimal:
    response = _order_response(order)
    for key in ("executedQty", "executedQuantity", "filled", "cumQty"):
        if response.get(key) is not None:
            return _decimal(response[key], "executed quantity")
    return Decimal(0)


def _position_quantity(position: dict) -> Decimal:
    for key in ("positionAmt", "positionAmount", "positionSize"):
        if position.get(key) is not None:
            return abs(_decimal(position[key], "position quantity"))
    raise ValueError("position quantity is unavailable")


def _position_side(position: dict) -> str:
    side = str(position.get("positionSide", position.get("positionType", ""))).upper()
    if side in {"LONG", "SHORT"}:
        return side
    amount = _decimal(position.get("positionAmt", "0"), "position amount")
    return "LONG" if amount > 0 else "SHORT" if amount < 0 else ""


def _precision(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} is unavailable")
    try:
        precision = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} is unavailable") from exc
    if not 0 <= precision <= 18 or str(value) != str(precision):
        raise ValueError(f"{name} is invalid")
    return precision


def _is_open(order: dict) -> bool:
    status = str(order.get("status", order.get("state", ""))).upper()
    return status in {"NEW", "PENDING", "PARTIALLY_FILLED", "PARTIALLYFILLED",
                      "ACKNOWLEDGED", "OPEN"}


def _wait_for_order(gateway, client, order_id, symbol, deadline):
    while time.monotonic() < deadline:
        current = gateway.fetch_order(order_id, symbol)
        state = current.get("state")
        response = _order_response(current)
        current = {**current, "response": response}
        if state in TERMINAL_STATES:
            return current
        if state not in {"ACKNOWLEDGED", "PARTIALLY_FILLED"}:
            return current
        time.sleep(min(1, max(0, deadline - time.monotonic())))
    return gateway.fetch_order(order_id, symbol)


def _open_orders(client, symbol):
    payload = client.open_orders(symbol=symbol, currency="VST")
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict):  # VST shape: {"orders": [...]}
        data = data.get("orders")
    if not isinstance(data, list) or any(
        not isinstance(row, dict) for row in data
    ):
        raise ValueError("open orders response is invalid")
    return data


def _positions(client, symbol):
    return _rows(client.positions(symbol=symbol, currency="VST"), "positions")


def _demo_recovery_check():
    """Exercise restart disarming in a fresh isolated state database."""
    from .exchange_state import ExchangeStateStore

    with tempfile.TemporaryDirectory(prefix="onyx-vst-recovery-") as temp_dir:
        store = ExchangeStateStore(os.path.join(temp_dir, "state.db"))
        store.record_engine_health(
            status="READY",
            reconciled=True,
        )
        store.request_operating_state("RUNNING")
        store.stop_on_engine_start()
        state = store.operating_state()
        return {
            "desired_state": state["desired_state"],
            "status": state["status"],
        }


def run_demo_acceptance(
    *,
    execute=False,
    symbol="BTC-USDT",
    quantity=None,
    leverage=5,
    margin_mode="ISOLATED",
    timeout=60,
    directions=("LONG", "SHORT"),
    _client=None,
    _gateway=None,
):
    """Run safe read-only checks, or an explicit sequential VST trade lifecycle."""
    if os.getenv("BINGX_DEMO_MODE", "").strip().lower() != "true":
        raise RuntimeError("BINGX_DEMO_MODE=true is required")
    if os.getenv("BINGX_BASE_URL", "") != VST_BASE_URL:
        raise RuntimeError("BINGX_BASE_URL must be the official BingX VST URL")
    if os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() != "false":
        raise RuntimeError("LIVE_TRADING_ENABLED must be false for demo acceptance")
    if execute and os.getenv("DEMO_TRADING_ENABLED", "").strip().lower() != "true":
        raise RuntimeError("DEMO_TRADING_ENABLED=true is required with --execute")
    if not os.getenv("BINGX_API_KEY", "").strip() or not os.getenv(
        "BINGX_API_SECRET", ""
    ).strip():
        raise RuntimeError("BingX demo credentials are missing")
    if not symbol or not symbol.endswith("-USDT"):
        raise ValueError("symbol must be a USDT-margined BingX contract")
    if not 5 <= timeout <= 600:
        raise ValueError("timeout must be between 5 and 600 seconds")
    directions = tuple(str(direction).upper() for direction in directions)
    if not directions or any(direction not in {"LONG", "SHORT"} for direction in directions):
        raise ValueError("directions must contain LONG or SHORT")

    client = _client or BingXClient()
    gateway = _gateway or (
        LiveExchangeGateway(enabled=True, client=client) if execute else None
    )
    steps: dict[str, dict] = {}
    report = {
        "environment": "DEMO_VST",
        "execute": bool(execute),
        "symbol": symbol,
        "started_at": time.time(),
        "steps": steps,
    }

    def finish(overall):
        report["finished_at"] = time.time()
        report["overall"] = overall
        return report

    try:
        synced = client.sync_time()
        if not synced:
            raise ValueError("server time synchronization failed")
        _mark(steps, "demo_authentication", "PASS",
              {"timestamp_synced": True, "endpoint": VST_BASE_URL})

        balance = _rows(client.account_balance(currency="VST"), "account balance")
        vst = next((row for row in balance if row.get("asset") == "VST"), None)
        if not vst or any(vst.get(key) is None for key in
                          ("balance", "equity", "availableMargin", "usedMargin")):
            raise ValueError("required VST account fields are unavailable")
        equity = _decimal(vst["equity"], "account equity")
        available = _decimal(vst["availableMargin"], "available margin")
        _mark(steps, "account_balance_available_margin", "PASS", {
            "equity": str(equity), "available_margin": str(available),
        })

        contracts = _rows(client.contracts(symbol=symbol), "contract")
        contract = next((row for row in contracts if row.get("symbol") == symbol), None)
        if not contract:
            raise ValueError("contract specification unavailable")
        if str(contract.get("status", "")) != "1":
            raise ValueError("BingX contract is not marked active")
        if str(contract.get("apiStateOpen", "")).lower() != "true":
            raise ValueError("BingX contract API entries are not enabled")
        if str(contract.get("apiStateClose", "")).lower() != "true":
            raise ValueError("BingX contract API closures are not enabled")
        quantity_precision = _precision(
            contract.get("quantityPrecision"), "quantity precision"
        )
        price_precision = _precision(
            contract.get("pricePrecision"), "price precision"
        )
        contract_min_qty = _decimal(
            contract.get("tradeMinQuantity"), "minimum contract quantity"
        )
        contract_min_notional = _decimal(
            contract.get("tradeMinUSDT"), "minimum contract notional"
        )
        # VST contract payloads omit maxLong/ShortLeverage; treat as
        # unbounded here — execution-time leverage readback enforces limits.
        max_long_leverage = (
            _decimal(contract["maxLongLeverage"], "maximum long leverage")
            if contract.get("maxLongLeverage") is not None else None
        )
        max_short_leverage = (
            _decimal(contract["maxShortLeverage"], "maximum short leverage")
            if contract.get("maxShortLeverage") is not None else None
        )
        rules_data = client.trading_rules(symbol).get("data")
        if not isinstance(rules_data, dict):
            raise ValueError("BingX trading rules are unavailable")
        rules_min_qty = _decimal(rules_data.get("minSizeCoin"), "minimum rule quantity")
        rules_min_notional = _decimal(
            rules_data.get("minSizeUsd"), "minimum rule notional"
        )
        maximum_open_orders = int(rules_data.get("maxNumOrder", 0))
        if maximum_open_orders < 2:
            raise ValueError("BingX open-order limit is unavailable or insufficient")
        _mark(steps, "contract_specifications", "PASS", {
            "symbol": symbol,
            "status": str(contract["status"]),
            "quantity_precision": quantity_precision,
            "price_precision": price_precision,
            "trade_min_quantity": str(max(contract_min_qty, rules_min_qty)),
            "trade_min_notional": str(max(contract_min_notional, rules_min_notional)),
        })

        depth_payload = client.depth(symbol, limit=5).get("data")
        if not isinstance(depth_payload, dict):
            raise ValueError("market depth response is invalid")
        bid = _decimal(depth_payload["bids"][0][0], "demo bid")
        ask = _decimal(depth_payload["asks"][0][0], "demo ask")
        if bid <= 0 or ask < bid:
            raise ValueError("invalid demo order book")
        _mark(steps, "market_data", "PASS", {"bid": str(bid), "ask": str(ask)})
    except Exception as exc:
        _mark(steps, "preflight", "FAIL", reason=type(exc).__name__)
        return finish("FAIL")

    lifecycle_steps = (
        "leverage_configuration", "margin_mode", "long_order", "short_order",
        "order_acknowledgement", "actual_fills", "partial_fill_reconciliation",
        "stop_loss", "take_profit", "exchange_protection_readback",
        "protection_resizing", "position_closure", "fees_and_pnl",
        "account_reconciliation", "stop", "restart_disarmed", "fresh_start",
    )
    if not execute:
        for name in lifecycle_steps:
            _mark(steps, name, "BLOCKED",
                  reason="read-only mode; pass --execute for explicitly authorized VST writes")
        return finish("BLOCKED_READ_ONLY")
    if quantity is None:
        for name in lifecycle_steps:
            _mark(steps, name, "BLOCKED", reason="--quantity is required")
        return finish("BLOCKED")

    try:
        qty = _decimal(quantity, "demo quantity")
        leverage = int(leverage)
        mode = margin_mode.upper()
        if qty <= 0 or not 1 <= leverage <= 125:
            raise ValueError("quantity or leverage is outside supported bounds")
        if max(0, -qty.as_tuple().exponent) > quantity_precision:
            raise ValueError("quantity exceeds BingX contract precision")
        if mode not in {"CROSSED", "ISOLATED"}:
            raise ValueError("unsupported margin mode")
        minimum_quantity = max(contract_min_qty, rules_min_qty)
        if qty < minimum_quantity:
            raise ValueError("quantity is below BingX minimum")
        notional = qty * ask
        minimum_notional = max(
            Decimal(5), contract_min_notional, rules_min_notional,
        )
        maximum_notional = equity * Decimal("0.10")
        if notional < minimum_notional:
            raise ValueError("quantity is below the configured/exchange minimum notional")
        if notional > maximum_notional:
            raise ValueError("demo notional exceeds 10% of current VST equity")
        if notional / Decimal(leverage) > available:
            raise ValueError("available margin is insufficient for demo quantity")
        dual = client.position_mode().get("data")
        if not isinstance(dual, dict):
            raise ValueError("position mode readback unavailable")
        dual_enabled = str(dual.get("dualSidePosition", "")).lower() == "true"
        if not dual_enabled:
            raise ValueError("demo account must already be in dual-side position mode")

        existing_positions = [
            row for row in _positions(client, None)
            if _position_quantity(row) > 0
        ]
        existing_orders = _open_orders(client, None)
        if existing_positions or existing_orders:
            raise ValueError(
                "selected symbol must have no existing positions or open orders; "
                "runner will not manage pre-existing account state"
            )

        for side in ("LONG", "SHORT"):
            gateway.set_margin_mode(symbol, mode.lower())
            gateway.set_leverage(symbol, leverage, side=side)
        margin_readback = client.margin_type(symbol).get("data")
        leverage_readback = client.leverage(symbol).get("data")
        if (
            not isinstance(margin_readback, dict)
            or margin_readback.get("marginType") != mode
            or not isinstance(leverage_readback, dict)
            or int(leverage_readback.get("longLeverage", -1)) != leverage
            or int(leverage_readback.get("shortLeverage", -1)) != leverage
        ):
            raise ValueError("leverage or margin mode readback mismatch")
        for side, side_maximum in (
            ("LONG", max_long_leverage),
            ("SHORT", max_short_leverage),
        ):
            if side_maximum is not None and Decimal(leverage) > side_maximum:
                raise ValueError(f"requested leverage exceeds {side.lower()} contract maximum")
            value_capacity = leverage_readback.get(f"available{side.title()}Val")
            quantity_capacity = leverage_readback.get(f"available{side.title()}Vol")
            if value_capacity is not None:
                capacity_notional = _decimal(
                    value_capacity, f"available {side.lower()} notional"
                )
            elif quantity_capacity is not None:
                capacity_notional = (
                    _decimal(quantity_capacity, f"available {side.lower()} quantity")
                    * ask
                )
            else:
                raise ValueError(f"exchange {side.lower()} capacity is unavailable")
            if notional > capacity_notional:
                raise ValueError(f"demo notional exceeds exchange {side.lower()} capacity")
        _mark(steps, "leverage_configuration", "PASS", {"leverage": leverage})
        _mark(steps, "margin_mode", "PASS", {"margin_mode": mode})
    except Exception as exc:
        _mark(steps, "preflight", "FAIL", reason=type(exc).__name__)
        for name in lifecycle_steps:
            if name not in steps:
                _mark(steps, name, "BLOCKED",
                      reason="demo account precondition or configuration failed")
        return finish("FAIL")

    cutoff = time.monotonic() + timeout
    fee_total = Decimal(0)
    realized_total = Decimal(0)
    lifecycle_failed = False

    for direction in directions:
        position_side = direction
        side_steps = report.setdefault("side_lifecycles", {}).setdefault(
            direction, {}
        )
        order_side = "BUY" if direction == "LONG" else "SELL"
        entry_id = f"onyxdemo{uuid.uuid4().hex}"
        protection_ids: list[str] = []
        open_position: dict | None = None
        position_closed = False
        try:
            # Never submit the next side until this side is closed and reconciled.
            submitted = gateway.submit_market_order(
                symbol, order_side, str(qty), entry_id,
                position_side=position_side,
            )
            exchange_id = submitted.get("orderId")
            if not exchange_id or submitted.get("state") in {"UNKNOWN", "REJECTED"}:
                raise ValueError("entry acknowledgement is ambiguous or rejected")
            final = _wait_for_order(gateway, client, exchange_id, symbol, cutoff)
            filled_qty = _executed_quantity(final)
            if final.get("state") not in TERMINAL_STATES:
                cancelled = gateway.cancel_order(exchange_id, symbol)
                if cancelled.get("state") != "CANCELLED":
                    raise ValueError("entry remainder cancellation is unconfirmed")
                final = gateway.fetch_order(exchange_id, symbol)
                filled_qty = _executed_quantity(final)
            if filled_qty <= 0 or final.get("state") not in TERMINAL_STATES:
                raise ValueError("entry fill could not be verified")
            _mark(steps, f"{direction.lower()}_order", "PASS", {
                "exchange_order_id": str(exchange_id), "state": final["state"],
            })
            _mark(side_steps, "order_acknowledgement", "PASS", {
                "direction": direction, "exchange_order_id": str(exchange_id),
            })
            _mark(side_steps, "actual_fills", "PASS", {
                "exchange_order_id": str(exchange_id),
                "filled_quantity": str(filled_qty),
                "average_price": str(_order_response(final).get("avgPrice", "")),
            })
            partial = filled_qty < qty or final.get("state") == "PARTIALLY_FILLED"
            _mark(side_steps, "partial_fill_reconciliation",
                  "PASS" if partial else "NOT_OBSERVED", {
                      "requested_quantity": str(qty),
                      "filled_quantity": str(filled_qty),
                      "partial_fill_observed": partial,
                  })

            positions = _positions(client, symbol)
            matches = [row for row in positions
                       if _position_side(row) == position_side
                       and _position_quantity(row) > 0]
            if len(matches) != 1:
                raise ValueError("filled position could not be uniquely reconciled")
            open_position = matches[0]
            actual_qty = _position_quantity(open_position)
            if actual_qty != filled_qty:
                raise ValueError("exchange position quantity differs from actual fill")
            position_id = open_position.get("positionId")
            if position_id in (None, ""):
                raise ValueError("exchange position ID unavailable for safe closure")

            stop = bid * Decimal("0.98") if direction == "LONG" else ask * Decimal("1.02")
            take = ask * Decimal("1.02") if direction == "LONG" else bid * Decimal("0.98")
            price_quantum = Decimal(1).scaleb(-price_precision)
            stop = stop.quantize(
                price_quantum,
                rounding=ROUND_FLOOR if direction == "LONG" else ROUND_CEILING,
            )
            take = take.quantize(
                price_quantum,
                rounding=ROUND_CEILING if direction == "LONG" else ROUND_FLOOR,
            )
            protection_specs = (
                ("stop_loss", "STOP_MARKET", stop),
                ("take_profit", "TAKE_PROFIT_MARKET", take),
            )
            for name, order_type, trigger in protection_specs:
                protection = gateway.submit_order(
                    symbol, order_type,
                    "SELL" if direction == "LONG" else "BUY",
                    str(actual_qty),
                    position_side=position_side,
                    stop_price=str(trigger),
                )
                protection_id = protection.get("orderId")
                if not protection_id or protection.get("state") in {"UNKNOWN", "REJECTED"}:
                    raise ValueError(f"{name} acknowledgement is ambiguous or rejected")
                protection_ids.append(str(protection_id))
                _mark(side_steps, name, "PASS", {
                    "exchange_order_id": str(protection_id),
                    "trigger": str(trigger), "quantity": str(actual_qty),
                })

            active = _open_orders(client, symbol)
            for name, order_type, trigger in protection_specs:
                matching = [row for row in active
                            if str(row.get("orderId", row.get("orderID", "")))
                            == protection_ids[0 if name == "stop_loss" else 1]]
                if len(matching) != 1 or not _is_open(matching[0]):
                    raise ValueError(f"{name} not verified active on exchange")
                observed_qty = _decimal(
                    matching[0].get("quantity", matching[0].get("origQty", "0")),
                    f"{name} quantity",
                )
                observed_trigger = _decimal(
                    matching[0].get("stopPrice", matching[0].get("triggerPrice", "0")),
                    f"{name} trigger",
                )
                expected_type = order_type
                expected_side = "SELL" if direction == "LONG" else "BUY"
                if (
                    observed_qty != actual_qty
                    or observed_trigger != trigger
                    or str(matching[0].get("type", "")).upper() != expected_type
                    or str(matching[0].get("side", "")).upper() != expected_side
                    or str(matching[0].get("positionSide", "")).upper() != direction
                ):
                    raise ValueError(f"{name} readback does not match the position")
            _mark(side_steps, "exchange_protection_readback", "PASS", {
                "position_side": direction,
                "position_quantity": str(actual_qty),
                "protection_order_ids": protection_ids,
            })
            was_resized = actual_qty != qty
            _mark(side_steps, "protection_resizing",
                  "PASS" if was_resized else "NOT_OBSERVED", {
                "requested_quantity": str(qty),
                "filled_quantity": str(filled_qty),
                "protected_quantity": str(actual_qty),
                "adjusted_to_actual_fill": was_resized,
            })

            close_response = client.close_position(str(position_id))
            close_data = (
                close_response.get("data", {})
                if isinstance(close_response, dict) else {}
            )
            close_order_id = (
                close_data.get("orderID", close_data.get("orderId"))
                if isinstance(close_data, dict) else None
            )
            close_deadline = min(cutoff, time.monotonic() + 30)
            while time.monotonic() < close_deadline:
                after_close = _positions(client, symbol)
                still_open = [row for row in after_close
                              if _position_side(row) == direction
                              and _position_quantity(row) > 0]
                if not still_open:
                    open_position = None
                    position_closed = True
                    break
                time.sleep(1)
            if open_position is not None:
                raise ValueError("position closure was not confirmed")
            for protection_id in protection_ids:
                result = gateway.cancel_order(protection_id, symbol)
                if result.get("state") not in {"CANCELLED", "FILLED"}:
                    raise ValueError("protection cancellation is unconfirmed")
            if _open_orders(client, symbol):
                raise ValueError("selected symbol has remaining open orders after cleanup")
            _mark(side_steps, "position_closure", "PASS", {
                "position_side": direction, "position_id": str(position_id),
                "protection_orders_cancelled": len(protection_ids),
            })

            if close_order_id in (None, ""):
                raise ValueError("close order ID unavailable for reconciliation")
            history_payload = client.position_history_v2(
                symbol=symbol,
                startTime=int(report["started_at"] * 1000) - 1,
                endTime=int(time.time() * 1000),
                pageIndex=0,
                pageSize=1000,
            )
            history = _rows(history_payload, "position history")
            closed = [
                row for row in history
                if str(row.get("positionSide", "")).upper() == direction
                and str(row.get("closeAllPositions", "")).lower() == "true"
                and int(row.get("openTime", 0)) >= int(report["started_at"] * 1000) - 1
            ]
            if len(closed) != 1:
                raise ValueError("closed position accounting is not uniquely available")
            accounting = closed[0]
            if (
                _decimal(accounting.get("positionAmt"), "history position quantity")
                != actual_qty
                or _decimal(
                    accounting.get("closePositionAmt"), "closed position quantity"
                ) != actual_qty
            ):
                raise ValueError("closed position history quantity does not match the fill")
            commission = _decimal(
                accounting.get("positionCommission"), "position commission"
            )
            realized = _decimal(accounting.get("realizedProfit"), "realized PnL")
            net = _decimal(accounting.get("netProfit"), "net PnL")
            funding = _decimal(accounting.get("totalFunding"), "funding")
            fee_total += commission
            realized_total += realized
            report.setdefault("position_accounting", []).append({
                "position_side": direction,
                "commission": str(commission),
                "funding": str(funding),
                "realized_pnl": str(realized),
                "net_pnl": str(net),
            })
        except Exception as exc:
            lifecycle_failed = True
            _mark(side_steps, "lifecycle", "FAIL",
                  reason=f"{type(exc).__name__}: {exc}")
            _mark(steps, f"{direction.lower()}_order", "FAIL",
                  reason=f"{type(exc).__name__}: {exc}")
            # Emergency closure is scoped to the exact position ID discovered above.
            if open_position and open_position.get("positionId") not in (None, ""):
                try:
                    client.close_position(str(open_position["positionId"]))
                    remaining = [
                        row for row in _positions(client, symbol)
                        if _position_side(row) == direction
                        and _position_quantity(row) > 0
                    ]
                    if remaining:
                        raise ValueError("emergency close is not confirmed")
                    for protection_id in protection_ids:
                        cancelled = gateway.cancel_order(protection_id, symbol)
                        if cancelled.get("state") not in {"CANCELLED", "FILLED"}:
                            raise ValueError("emergency protection cleanup is unconfirmed")
                    if _open_orders(client, symbol):
                        raise ValueError("unclassified open orders remain after emergency close")
                    _mark(side_steps, "emergency_close", "PASS", {
                        "position_id": str(open_position["positionId"]),
                        "protection_orders_cancelled": len(protection_ids),
                    })
                except Exception as close_exc:
                    _mark(side_steps, "emergency_close", "FAIL",
                          reason=f"{type(close_exc).__name__}: {close_exc}")
            elif position_closed:
                _mark(side_steps, "emergency_close", "PASS", {
                    "position_state": "already verified closed",
                })
            else:
                _mark(
                    side_steps,
                    "emergency_close",
                    "FAIL",
                    reason="position identity is uncertain; inspect VST account immediately",
                )
            break

    if not lifecycle_failed and all(
        f"{direction.lower()}_order" in steps
        and steps[f"{direction.lower()}_order"]["status"] == "PASS"
        for direction in directions
    ):
        try:
            _mark(steps, "fees_and_pnl", "PASS", {
                "commission": str(fee_total),
                "funding": str(sum(
                    (_decimal(item["funding"], "position funding")
                     for item in report.get("position_accounting", [])),
                    Decimal(0),
                )),
                "realized_pnl": str(realized_total),
                "net_pnl": str(sum(
                    (_decimal(item["net_pnl"], "net PnL")
                     for item in report.get("position_accounting", [])),
                    Decimal(0),
                )),
                "source": "BingX position history V2",
            })
            final_positions = [
                row for row in _positions(client, None)
                if _position_quantity(row) > 0
            ]
            final_orders = _open_orders(client, None)
            if final_positions or final_orders:
                raise ValueError("selected symbol is not flat after acceptance run")
            final_balance = _rows(
                client.account_balance(currency="VST"), "account balance"
            )
            final_vst = next(row for row in final_balance if row.get("asset") == "VST")
            _mark(steps, "account_reconciliation", "PASS", {
                "open_positions": 0,
                "open_orders": 0,
                "equity": str(_decimal(final_vst["equity"], "final equity")),
                "available_margin": str(_decimal(
                    final_vst["availableMargin"], "final available margin"
                )),
            })
        except Exception as exc:
            lifecycle_failed = True
            _mark(steps, "account_reconciliation", "FAIL",
                  reason=type(exc).__name__)

    # The isolated state-store test is not a substitute for exercising the
    # deployed service STOP or a process restart against the exchange.
    _mark(steps, "stop", "BLOCKED",
          reason="engine STOP requires the deployed engine/dashboard service")
    try:
        recovered_state = _demo_recovery_check()
        if recovered_state["desired_state"] != "STOPPED":
            raise ValueError("fresh state store did not recover disarmed")
        _mark(steps, "restart_disarmed", "PASS", {
            **recovered_state,
            "scope": "isolated local state-store test",
        })
    except Exception as exc:
        _mark(steps, "restart_disarmed", "FAIL", reason=type(exc).__name__)
        lifecycle_failed = True
    _mark(steps, "fresh_start", "BLOCKED",
          reason="fresh START must be verified against the deployed engine")

    if lifecycle_failed:
        return finish("FAIL")
    required = [step["status"] for name, step in steps.items()
                if name != "partial_fill_reconciliation"]
    return finish("PASS" if all(status == "PASS" for status in required)
                  else "PARTIAL")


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
    return 0 if report["overall"] in {
        "PASS", "PARTIAL", "BLOCKED_READ_ONLY", "BLOCKED"
    } else 1


if __name__ == "__main__":
    raise SystemExit(main())
