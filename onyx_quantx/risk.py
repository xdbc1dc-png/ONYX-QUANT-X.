"""Shared equity-based portfolio sizing and guardrails."""
from dataclasses import dataclass
import math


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
