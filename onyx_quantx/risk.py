"""Shared equity-based portfolio sizing and guardrails."""
import math
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .futures import ContractSpec, contract_quantity, notional_value


@dataclass(frozen=True)
class RiskLimits:
    risk_per_trade: float = .005
    max_position_pct: float = .10
    max_total_exposure_pct: float = .30
    max_daily_loss_pct: float = .02
    max_drawdown_pct: float = .08
    fee_rate: float = .001
    slippage_rate: float = .0005
    min_notional: float = 5.0


def _finite_positive(value, name):
    if (isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0):
        raise ValueError(f"{name} must be finite and positive")


def validate_risk_limits(limits):
    if not isinstance(limits, RiskLimits):
        raise ValueError("limits must be RiskLimits")
    fields = {
        "risk_per_trade": limits.risk_per_trade,
        "max_position_pct": limits.max_position_pct,
        "max_total_exposure_pct": limits.max_total_exposure_pct,
        "max_daily_loss_pct": limits.max_daily_loss_pct,
        "max_drawdown_pct": limits.max_drawdown_pct,
        "fee_rate": limits.fee_rate,
        "slippage_rate": limits.slippage_rate,
        "min_notional": limits.min_notional,
    }
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        for value in fields.values()
    ):
        raise ValueError("all risk limits must be finite numbers")
    if not 0 < limits.risk_per_trade <= .02:
        raise ValueError("invalid risk_per_trade")
    if not 0 < limits.max_position_pct <= 1:
        raise ValueError("invalid max_position_pct")
    if not 0 < limits.max_total_exposure_pct <= 1:
        raise ValueError("invalid max_total_exposure_pct")
    if not 0 < limits.max_daily_loss_pct < 1:
        raise ValueError("invalid max_daily_loss_pct")
    if not 0 < limits.max_drawdown_pct < 1:
        raise ValueError("invalid max_drawdown_pct")
    if not 0 <= limits.fee_rate < 1 or not 0 <= limits.slippage_rate < 1:
        raise ValueError("invalid execution costs")
    if limits.min_notional <= 0:
        raise ValueError("invalid minimum notional")
    return limits


def size_position(
    equity,
    price,
    stop_distance,
    limits=RiskLimits(),
    current_exposure=0.0,
    day_start_equity=None,
    peak_equity=None,
    available_cash=None,
):
    """Size from current equity, exposure and actually available cash."""

    _finite_positive(equity, "equity")
    _finite_positive(price, "price")
    _finite_positive(stop_distance, "stop distance")

    validate_risk_limits(limits)

    if (
        isinstance(current_exposure, bool)
        or not isinstance(current_exposure, (int, float))
        or not math.isfinite(current_exposure)
        or current_exposure < 0
    ):
        raise ValueError("current exposure must be finite and nonnegative")

    if available_cash is not None:
        if (
            isinstance(available_cash, bool)
            or not isinstance(available_cash, (int, float))
            or not math.isfinite(available_cash)
            or available_cash < 0
        ):
            raise ValueError("available cash must be finite and nonnegative")

    if day_start_equity is not None:
        _finite_positive(day_start_equity, "day start equity")
        if equity <= day_start_equity * (1 - limits.max_daily_loss_pct):
            return _reject("daily loss limit reached")

    if peak_equity is not None:
        _finite_positive(peak_equity, "peak equity")
        if equity <= peak_equity * (1 - limits.max_drawdown_pct):
            return _reject("drawdown kill switch active")

    stop_pct = stop_distance / price
    if not math.isfinite(stop_pct) or not 0 < stop_pct <= .20:
        return _reject("invalid stop distance")

    risk_budget = equity * limits.risk_per_trade

    # Includes estimated stop movement and round-trip execution costs.
    cost_rate = 2 * (limits.fee_rate + limits.slippage_rate)
    risk_notional = risk_budget / (stop_pct + cost_rate)

    # Enforce exposure limits against the conservative slippage-adjusted
    # entry fill, not the unadjusted reference price.
    entry_exposure_multiplier = 1 + limits.slippage_rate

    position_cap = (
        equity * limits.max_position_pct
        / entry_exposure_multiplier
    )
    exposure_cap = (
        equity * limits.max_total_exposure_pct - current_exposure
    ) / entry_exposure_multiplier

    # Conservative buy-side affordability, including entry slippage and fee.
    cash_cap = math.inf
    if available_cash is not None:
        cash_multiplier = (
            (1 + limits.slippage_rate) * (1 + limits.fee_rate)
        )
        cash_cap = available_cash / cash_multiplier

    notional = max(
        0.0,
        min(risk_notional, position_cap, exposure_cap, cash_cap)
    )

    if notional < limits.min_notional:
        return _reject("below minimum notional or available capital")

    return {
        "allowed": True,
        "reason": "sized within configured limits",
        "quantity": notional / price,
        "notional": notional,
        "stop_pct": stop_pct,
        "risk_budget": risk_budget,
        "risk_notional": risk_notional,
        "position_cap": position_cap,
        "exposure_cap": max(0.0, exposure_cap),
        "cash_cap": cash_cap,
        "estimated_round_trip_cost": notional * cost_rate,
    }


def _reject(reason):
    return {
        "allowed": False,
        "reason": reason,
        "quantity": 0.0,
        "notional": 0.0,
    }


@dataclass(frozen=True)
class FuturesRiskLimits:
    # Blueprint default: 1% of current equity per position (dynamic sizing).
    # Callers may pass a more conservative value explicitly.
    risk_per_trade: float = .01
    max_position_notional_pct: float = .10
    max_portfolio_exposure_pct: float = .30
    max_leverage: float = 5.0
    max_correlated_exposure_pct: float = .15
    max_open_positions: int = 3
    max_daily_loss_pct: float = .02
    max_drawdown_pct: float = .08
    min_liquidity_usd: float = 1_000_000.0
    max_spread_bps: float = 20.0
    stale_data_after_seconds: float = 30.0
    estimated_fee_rate: float = .001
    estimated_slippage_rate: float = .0005
    minimum_notional: float = 5.0


def validate_futures_risk_limits(limits):
    if not isinstance(limits, FuturesRiskLimits):
        raise ValueError("limits must be FuturesRiskLimits")
    numeric = (
        limits.risk_per_trade,
        limits.max_position_notional_pct,
        limits.max_portfolio_exposure_pct,
        limits.max_leverage,
        limits.max_correlated_exposure_pct,
        limits.max_open_positions,
        limits.max_daily_loss_pct,
        limits.max_drawdown_pct,
        limits.min_liquidity_usd,
        limits.max_spread_bps,
        limits.stale_data_after_seconds,
        limits.estimated_fee_rate,
        limits.estimated_slippage_rate,
        limits.minimum_notional,
    )
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) for value in numeric):
        raise ValueError("all futures risk limits must be finite")
    if not 0 < limits.risk_per_trade <= .02:
        raise ValueError("invalid futures risk_per_trade")
    if not 0 < limits.max_position_notional_pct <= 1:
        raise ValueError("invalid max_position_notional_pct")
    if not 0 < limits.max_portfolio_exposure_pct <= 1:
        raise ValueError("invalid max_portfolio_exposure_pct")
    if not 1 <= limits.max_leverage <= 125:
        raise ValueError("invalid max_leverage")
    if not 0 < limits.max_correlated_exposure_pct <= 1:
        raise ValueError("invalid max_correlated_exposure_pct")
    if isinstance(limits.max_open_positions, bool) or limits.max_open_positions < 1:
        raise ValueError("invalid max_open_positions")
    if not 0 < limits.max_daily_loss_pct < 1:
        raise ValueError("invalid futures max_daily_loss_pct")
    if not 0 < limits.max_drawdown_pct < 1:
        raise ValueError("invalid futures max_drawdown_pct")
    if limits.min_liquidity_usd < 0:
        raise ValueError("invalid min_liquidity_usd")
    if limits.max_spread_bps <= 0:
        raise ValueError("invalid max_spread_bps")
    if limits.stale_data_after_seconds <= 0:
        raise ValueError("invalid stale_data_after_seconds")
    if (
        limits.estimated_fee_rate < 0
        or limits.estimated_fee_rate >= 1
        or limits.estimated_slippage_rate < 0
        or limits.estimated_slippage_rate >= 1
        or limits.minimum_notional <= 0
    ):
        raise ValueError("invalid execution cost or minimum notional")
    return limits


def validate_futures_order(
    equity,
    available_margin,
    reserved_margin,
    proposed_notional,
    leverage,
    spread_bps,
    liquidity_usd,
    data_age_seconds,
    exchange_connected,
    open_position_count,
    current_exposure,
    correlated_exposure,
    day_start_equity,
    peak_equity,
    limits=FuturesRiskLimits(),
):
    """Central fail-closed pre-trade gate for USDT-margined positions."""
    limits = validate_futures_risk_limits(limits)
    try:
        equity = Decimal(str(equity))
        available_margin = Decimal(str(available_margin))
        reserved_margin = Decimal(str(reserved_margin))
        proposed_notional = Decimal(str(proposed_notional))
        leverage = Decimal(str(leverage))
        spread_bps = Decimal(str(spread_bps))
        liquidity_usd = Decimal(str(liquidity_usd))
        data_age_seconds = Decimal(str(data_age_seconds))
        open_position_count = Decimal(str(open_position_count))
        current_exposure = Decimal(str(current_exposure))
        correlated_exposure = Decimal(str(correlated_exposure))
        day_start_equity = Decimal(str(day_start_equity))
        peak_equity = Decimal(str(peak_equity))
    except (InvalidOperation, TypeError, ValueError):
        return _reject("non-finite futures risk input")
    decimal_values = (
        equity, available_margin, reserved_margin, proposed_notional,
        leverage, spread_bps, liquidity_usd, data_age_seconds,
        open_position_count, current_exposure, correlated_exposure,
        day_start_equity, peak_equity,
    )
    if any(not value.is_finite() for value in decimal_values):
        return _reject("non-finite futures risk input")
    if exchange_connected is not True:
        return _reject("exchange disconnected")
    if equity <= 0 or available_margin < 0:
        return _reject("no available margin")
    if reserved_margin < 0:
        return _reject("invalid reserved margin")
    if proposed_notional <= 0:
        return _reject("invalid proposed notional")
    if (
        spread_bps < 0 or liquidity_usd < 0 or data_age_seconds < 0
        or open_position_count < 0
        or open_position_count != open_position_count.to_integral_value()
        or current_exposure < 0 or correlated_exposure < 0
        or day_start_equity <= 0 or peak_equity <= 0
    ):
        return _reject("invalid futures risk input")
    if proposed_notional < Decimal(str(limits.minimum_notional)):
        return _reject("below minimum notional")
    if leverage <= 0 or leverage > Decimal(str(limits.max_leverage)):
        return _reject("leverage limit breached")
    if spread_bps > Decimal(str(limits.max_spread_bps)):
        return _reject("spread limit breached")
    if liquidity_usd < Decimal(str(limits.min_liquidity_usd)):
        return _reject("liquidity limit breached")
    if data_age_seconds > Decimal(str(limits.stale_data_after_seconds)):
        return _reject("stale market data")
    if open_position_count >= Decimal(str(limits.max_open_positions)):
        return _reject("maximum open positions reached")
    if equity <= day_start_equity * (
        Decimal(1) - Decimal(str(limits.max_daily_loss_pct))
    ):
        return _reject("daily loss limit reached")
    if equity <= peak_equity * (
        Decimal(1) - Decimal(str(limits.max_drawdown_pct))
    ):
        return _reject("drawdown kill switch active")
    if proposed_notional > equity * Decimal(str(limits.max_position_notional_pct)):
        return _reject("position notional limit breached")
    if (
        current_exposure + proposed_notional
        > equity * Decimal(str(limits.max_portfolio_exposure_pct))
    ):
        return _reject("portfolio exposure limit breached")
    if (
        correlated_exposure + proposed_notional
        > equity * Decimal(str(limits.max_correlated_exposure_pct))
    ):
        return _reject("correlated exposure limit breached")
    required_margin = proposed_notional / leverage
    if required_margin + reserved_margin > available_margin:
        return _reject("insufficient or reserved margin")
    return {
        "allowed": True,
        "reason": "approved by central futures risk engine",
        "required_margin": required_margin,
        "proposed_notional": proposed_notional,
    }


def size_futures_order(
    equity,
    available_margin,
    reserved_margin,
    price,
    stop_distance,
    leverage,
    current_exposure,
    *,
    quantity_step,
    minimum_quantity,
    minimum_notional=None,
    contract_size=1.0,
    limits=FuturesRiskLimits(),
):
    """Calculate a futures quantity from current equity, stop risk and margin."""
    try:
        equity = Decimal(str(equity))
        available_margin = Decimal(str(available_margin))
        reserved_margin = Decimal(str(reserved_margin))
        price = Decimal(str(price))
        stop_distance = Decimal(str(stop_distance))
        leverage = Decimal(str(leverage))
        current_exposure = Decimal(str(current_exposure))
        quantity_step = Decimal(str(quantity_step))
        minimum_quantity = Decimal(str(minimum_quantity))
        contract_size = Decimal(str(contract_size))
    except (InvalidOperation, TypeError, ValueError):
        return _reject("non-finite futures sizing input")
    values = (
        equity, available_margin, reserved_margin, price, stop_distance,
        leverage, current_exposure, quantity_step, minimum_quantity,
        contract_size,
    )
    if any(not value.is_finite() for value in values):
        return _reject("non-finite futures sizing input")
    if (
        equity <= 0 or available_margin < 0 or reserved_margin < 0
        or price <= 0 or stop_distance <= 0 or leverage <= 0
        or current_exposure < 0 or quantity_step <= 0
        or minimum_quantity < 0 or contract_size <= 0
    ):
        return _reject("invalid futures sizing input")
    validate_futures_risk_limits(limits)

    try:
        minimum_notional = Decimal(str(
            limits.minimum_notional
            if minimum_notional is None
            else minimum_notional
        ))
    except (InvalidOperation, TypeError, ValueError):
        return _reject("invalid futures minimum notional")
    if not minimum_notional.is_finite() or minimum_notional <= 0:
        return _reject("invalid futures minimum notional")
    minimum_notional = max(minimum_notional, Decimal(str(limits.minimum_notional)))

    stop_fraction = stop_distance / price
    if not Decimal(0) < stop_fraction <= Decimal("0.20"):
        return _reject("invalid stop distance")
    risk_budget = equity * Decimal(str(limits.risk_per_trade))
    cost_fraction = Decimal(2) * (
        Decimal(str(limits.estimated_fee_rate))
        + Decimal(str(limits.estimated_slippage_rate))
    )
    risk_notional = risk_budget / (stop_fraction + cost_fraction)
    single_position_cap = equity * Decimal(
        str(limits.max_position_notional_pct)
    )
    portfolio_cap = (
        equity * Decimal(str(limits.max_portfolio_exposure_pct))
        - current_exposure
    )
    free_margin = max(Decimal(0), available_margin - reserved_margin)
    entry_fee_rate = Decimal(str(limits.estimated_fee_rate))
    margin_cap = free_margin / (Decimal(1) / leverage + entry_fee_rate)
    notional = min(
        risk_notional, single_position_cap, portfolio_cap, margin_cap
    )
    if notional < minimum_notional:
        return _reject("below exchange minimum notional or available capital")

    try:
        spec = ContractSpec.create(
            "sizing",
            contract_size=contract_size,
            minimum_quantity=minimum_quantity,
            quantity_step=quantity_step,
        )
        quantity = contract_quantity(spec, notional, price)
        actual_notional = notional_value(spec, quantity, price)
    except ValueError:
        return _reject("invalid contract precision metadata")
    if quantity <= 0 or actual_notional < minimum_notional:
        return _reject("rounded quantity is below exchange minimum")
    if actual_notional > notional:
        return _reject("rounded quantity exceeds portfolio sizing limit")

    required_margin = actual_notional / leverage
    return {
        "allowed": True,
        "reason": "sized within central futures risk limits",
        "quantity": quantity,
        "notional": actual_notional,
        "required_margin": required_margin,
        "risk_budget": risk_budget,
        "risk_notional": risk_notional,
        "single_position_cap": single_position_cap,
        "portfolio_cap": max(Decimal(0), portfolio_cap),
        "margin_cap": margin_cap,
        "estimated_round_trip_cost": actual_notional * cost_fraction,
    }
