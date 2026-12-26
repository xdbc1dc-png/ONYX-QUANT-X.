"""Precision-safe USDT-margined linear futures calculations."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, InvalidOperation

ZERO = Decimal(0)


def dec(value, name="value"):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    return result


@dataclass(frozen=True)
class ContractSpec:
    symbol: str
    contract_size: Decimal
    minimum_quantity: Decimal
    quantity_step: Decimal
    price_step: Decimal
    maintenance_margin_rate: Decimal
    maker_fee_rate: Decimal = Decimal(0)
    taker_fee_rate: Decimal = Decimal(0)

    @classmethod
    def create(cls, symbol, contract_size="1", minimum_quantity="0",
               quantity_step="1", price_step="0.01",
               maintenance_margin_rate="0.005",
               maker_fee_rate="0", taker_fee_rate="0"):
        values = {
            "contract_size": dec(contract_size, "contract_size"),
            "minimum_quantity": dec(minimum_quantity, "minimum_quantity"),
            "quantity_step": dec(quantity_step, "quantity_step"),
            "price_step": dec(price_step, "price_step"),
            "maintenance_margin_rate": dec(
                maintenance_margin_rate, "maintenance_margin_rate"
            ),
            "maker_fee_rate": dec(maker_fee_rate, "maker_fee_rate"),
            "taker_fee_rate": dec(taker_fee_rate, "taker_fee_rate"),
        }
        if values["contract_size"] <= ZERO:
            raise ValueError("contract_size must be positive")
        if values["minimum_quantity"] < ZERO or values["quantity_step"] <= ZERO:
            raise ValueError("invalid contract quantity constraints")
        if values["price_step"] <= ZERO:
            raise ValueError("price_step must be positive")
        if not ZERO <= values["maintenance_margin_rate"] < 1:
            raise ValueError("invalid maintenance_margin_rate")
        if not ZERO <= values["maker_fee_rate"] < 1:
            raise ValueError("invalid maker_fee_rate")
        if not ZERO <= values["taker_fee_rate"] < 1:
            raise ValueError("invalid taker_fee_rate")
        return cls(symbol=symbol, **values)


def contract_quantity(spec, notional, price):
    """Return quantity rounded down to the exchange quantity step."""
    notional = dec(notional, "notional")
    price = dec(price, "price")
    if notional < ZERO or price <= ZERO:
        raise ValueError("notional and price must be valid")
    raw = notional / (price * spec.contract_size)
    quantity = (raw / spec.quantity_step).to_integral_value(
        rounding=ROUND_DOWN
    ) * spec.quantity_step
    if quantity < spec.minimum_quantity:
        return ZERO
    return quantity


def notional_value(spec, quantity, price):
    quantity = dec(quantity, "quantity")
    price = dec(price, "price")
    if quantity < ZERO or price <= ZERO:
        raise ValueError("quantity and price must be valid")
    return quantity * spec.contract_size * price


def initial_margin(notional, leverage):
    notional = dec(notional, "notional")
    leverage = dec(leverage, "leverage")
    if notional < ZERO or leverage <= ZERO:
        raise ValueError("notional and leverage must be valid")
    return notional / leverage


def unrealised_pnl(spec, side, quantity, entry_price, mark_price):
    quantity = dec(quantity, "quantity")
    entry_price = dec(entry_price, "entry_price")
    mark_price = dec(mark_price, "mark_price")
    if quantity < ZERO or entry_price <= ZERO or mark_price <= ZERO:
        raise ValueError("invalid position values")
    if side not in {"long", "short"}:
        raise ValueError("side must be long or short")
    direction = Decimal(1) if side == "long" else Decimal(-1)
    return direction * (mark_price - entry_price) * quantity * spec.contract_size


def realised_pnl(spec, side, quantity, entry_price, exit_price,
                 entry_fee=ZERO, exit_fee=ZERO, funding=ZERO):
    gross = unrealised_pnl(
        spec, side, quantity, entry_price, exit_price
    )
    return gross - dec(entry_fee, "entry_fee") - dec(exit_fee, "exit_fee") - dec(funding, "funding")


def liquidation_price(spec, side, entry_price, quantity, maintenance_margin,
                      balance, leverage):
    """Approximate linear-perpetual liquidation for an isolated margin position."""
    entry = dec(entry_price, "entry_price")
    quantity = dec(quantity, "quantity")
    maintenance = dec(maintenance_margin, "maintenance_margin")
    balance = dec(balance, "balance")
    leverage = dec(leverage, "leverage")
    if entry <= ZERO or quantity <= ZERO or maintenance < ZERO:
        raise ValueError("invalid liquidation inputs")
    if balance < ZERO or leverage <= ZERO:
        raise ValueError("invalid balance or leverage")
    contract_quantity = quantity * spec.contract_size
    usable_margin = balance - maintenance
    if usable_margin < ZERO:
        raise ValueError("maintenance margin exceeds balance")
    if side == "long":
        result = entry - usable_margin / contract_quantity
    elif side == "short":
        result = entry + usable_margin / contract_quantity
    else:
        raise ValueError("side must be long or short")
    if result <= ZERO:
        raise ValueError("calculated liquidation price is not positive")
    return result


def account_equity(balance, unrealised_pnl, realised_pnl,
                   fees=ZERO, funding=ZERO):
    return (
        dec(balance, "balance")
        + dec(unrealised_pnl, "unrealised_pnl")
        + dec(realised_pnl, "realised_pnl")
        - dec(fees, "fees")
        - dec(funding, "funding")
    )
