"""Deterministic, look-ahead-free paper backtesting utilities."""

from __future__ import annotations

from dataclasses import asdict
import math

import pandas as pd

from .indicators import enrich
from .risk import RiskLimits, size_position


def backtest(
    ohlcv,
    strategy,
    starting_cash=100.0,
    limits=RiskLimits(),
    warmup=80,
    target_r=2.0,
):
    """Run a bar-by-bar paper simulation with stop/target fills on future bars."""
    if not isinstance(ohlcv, pd.DataFrame):
        raise ValueError("ohlcv must be a pandas DataFrame")
    if not math.isfinite(starting_cash) or starting_cash <= 0:
        raise ValueError("starting_cash must be positive and finite")
    if not callable(strategy):
        raise ValueError("strategy must be callable")

    frame = ohlcv.copy()
    required = {"open", "high", "low", "close", "volume"}
    if not required.issubset(frame.columns):
        raise ValueError("ohlcv is missing required columns")
    frame = frame.reset_index(drop=True)

    cash = float(starting_cash)
    peak_equity = cash
    position = None
    trades = []
    equity_curve = []

    for index in range(warmup, len(frame)):
        history = frame.iloc[: index + 1].copy()
        mark = float(frame.iloc[index]["close"])

        if position is not None:
            side = position["side"]
            exit_reason = None
            exit_price = mark

            bar_low = float(frame.iloc[index]["low"])
            bar_high = float(frame.iloc[index]["high"])
            if side == "long":
                if bar_low <= position["stop"]:
                    exit_price = position["stop"]
                    exit_reason = "stop_loss"
                elif bar_high >= position["target"]:
                    exit_price = position["target"]
                    exit_reason = "take_profit"
            else:
                if bar_high >= position["stop"]:
                    exit_price = position["stop"]
                    exit_reason = "stop_loss"
                elif bar_low <= position["target"]:
                    exit_price = position["target"]
                    exit_reason = "take_profit"

            if exit_reason:
                direction = 1.0 if side == "long" else -1.0
                gross = direction * (exit_price - position["entry"]) * position["quantity"]
                exit_fee = exit_price * position["quantity"] * limits.fee_rate
                net = gross - position["entry_fee"] - exit_fee

                if side == "long":
                    cash += exit_price * position["quantity"] - exit_fee
                else:
                    cash += position["entry_notional"] + gross - exit_fee

                trades.append({
                    "entry_index": position["entry_index"],
                    "exit_index": index,
                    "side": side,
                    "entry": position["entry"],
                    "exit": exit_price,
                    "quantity": position["quantity"],
                    "gross_pnl": gross,
                    "net_pnl": net,
                    "reason": exit_reason,
                })
                position = None

        if position is None:
            signal = strategy(history)
            if signal.side not in ("buy", "sell"):
                equity = cash
            else:
                equity = cash
                if signal.stop_distance <= 0:
                    equity = cash
                else:
                    equity = cash
                    sizing = size_position(
                        equity=equity,
                        price=mark,
                        stop_distance=float(signal.stop_distance),
                        limits=limits,
                        available_cash=cash,
                        peak_equity=peak_equity,
                    )
                    if sizing["allowed"]:
                        quantity = sizing["quantity"]
                        direction = 1 if signal.side == "buy" else -1
                        fill = mark * (1 + limits.slippage_rate * direction)
                        notional = fill * quantity
                        fee = notional * limits.fee_rate
                        if notional + fee <= cash:
                            stop = (
                                fill - float(signal.stop_distance)
                                if signal.side == "buy"
                                else fill + float(signal.stop_distance)
                            )
                            target_distance = float(signal.stop_distance) * target_r
                            target = (
                                fill + target_distance
                                if signal.side == "buy"
                                else fill - target_distance
                            )
                            cash -= notional + fee
                            position = {
                                "side": "long" if signal.side == "buy" else "short",
                                "entry": fill,
                                "entry_notional": notional,
                                "entry_fee": fee,
                                "quantity": quantity,
                                "stop": stop,
                                "target": target,
                                "entry_index": index,
                            }

        equity = cash
        if position is not None:
            direction = 1.0 if position["side"] == "long" else -1.0
            gross = direction * (mark - position["entry"]) * position["quantity"]
            estimated_exit_fee = mark * position["quantity"] * limits.fee_rate
            equity += position["entry_notional"] + gross - estimated_exit_fee
        peak_equity = max(peak_equity, equity)
        equity_curve.append(equity)

    if position is not None:
        index = len(frame) - 1
        mark = float(frame.iloc[index]["close"])
        direction = 1.0 if position["side"] == "long" else -1.0
        gross = direction * (mark - position["entry"]) * position["quantity"]
        exit_fee = mark * position["quantity"] * limits.fee_rate
        net = gross - position["entry_fee"] - exit_fee
        if position["side"] == "long":
            cash += mark * position["quantity"] - exit_fee
        else:
            cash += position["entry_notional"] + gross - exit_fee
        trades.append({
            "entry_index": position["entry_index"],
            "exit_index": index,
            "side": position["side"],
            "entry": position["entry"],
            "exit": mark,
            "quantity": position["quantity"],
            "gross_pnl": gross,
            "net_pnl": net,
            "reason": "end_of_data",
        })
        position = None
        equity = cash
        peak_equity = max(peak_equity, equity)
        if equity_curve:
            equity_curve[-1] = equity

    wins = sum(1 for trade in trades if trade["net_pnl"] > 0)
    final_equity = float(cash)
    max_equity = starting_cash
    max_drawdown = 0.0
    for equity in equity_curve:
        max_equity = max(max_equity, equity)
        max_drawdown = max(max_drawdown, (max_equity - equity) / max_equity)

    return {
        "starting_cash": float(starting_cash),
        "final_equity": final_equity,
        "total_return_pct": (final_equity / starting_cash - 1) * 100,
        "max_drawdown_pct": max_drawdown * 100,
        "trade_count": len(trades),
        "win_count": wins,
        "win_rate_pct": (wins / len(trades) * 100) if trades else 0.0,
        "trades": trades,
        "equity_curve": equity_curve,
        "limits": asdict(limits),
    }
