"""Chronological, cost-aware paper backtesting utilities."""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import pandas as pd

from .indicators import validate_ohlcv
from .risk import RiskLimits, size_position, validate_risk_limits


@dataclass(frozen=True)
class BacktestSignal:
    side: str
    stop_distance: float
    strategy: str = "strategy"

    def __post_init__(self):
        if self.side not in {"buy", "sell", "flat"}:
            raise ValueError("signal side must be buy, sell or flat")
        if (
            isinstance(self.stop_distance, bool)
            or not isinstance(self.stop_distance, (int, float))
            or not math.isfinite(self.stop_distance)
            or self.stop_distance < 0
            or (self.side in {"buy", "sell"} and self.stop_distance == 0)
        ):
            raise ValueError("signal stop distance must be finite and positive")
        if not isinstance(self.strategy, str) or not self.strategy.strip():
            raise ValueError("signal strategy is required")


@dataclass
class _Position:
    side: str
    quantity: float
    entry_price: float
    entry_notional: float
    entry_fee: float
    stop_price: float
    target_price: float
    opened_at: object
    strategy: str


def _finite_positive(value, name):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be finite and positive")


def _exit_reason(position, candle):
    if position.side == "long":
        stop_hit = candle.low <= position.stop_price
        target_hit = candle.high >= position.target_price
        if stop_hit:
            return "stop_loss", min(candle.open, position.stop_price)
        if target_hit:
            return "take_profit", position.target_price
    else:
        stop_hit = candle.high >= position.stop_price
        target_hit = candle.low <= position.target_price
        if stop_hit:
            return "stop_loss", max(candle.open, position.stop_price)
        if target_hit:
            return "take_profit", position.target_price
    return None, None


def performance_metrics(
    trades,
    equity_curve,
    starting_cash,
    fee_paid,
    slippage_paid,
    benchmark_return_pct=0.0,
    periods_per_year=365 * 24 * 60,
):
    """Summarize closed trades and marked-to-market account returns."""
    _finite_positive(starting_cash, "starting_cash")
    _finite_positive(periods_per_year, "periods_per_year")
    for value, name in (
        (fee_paid, "fee_paid"),
        (slippage_paid, "slippage_paid"),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError(f"{name} must be finite and nonnegative")
    if (
        isinstance(benchmark_return_pct, bool)
        or not isinstance(benchmark_return_pct, (int, float))
        or not math.isfinite(benchmark_return_pct)
    ):
        raise ValueError("benchmark return must be finite")
    pnls = [float(trade["net_pnl"]) for trade in trades]
    if any(not math.isfinite(value) for value in pnls):
        raise ValueError("trade P&L must be finite")
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    returns = pd.Series(equity_curve, dtype="float64").pct_change().dropna()
    if any(not math.isfinite(float(value)) or float(value) <= 0
           for value in equity_curve):
        raise ValueError("equity curve values must be finite and positive")
    downside = returns[returns < 0]
    standard_deviation = returns.std(ddof=1)
    downside_deviation = math.sqrt(float((downside.pow(2)).mean())) if len(downside) else 0.0
    mean_return = float(returns.mean()) if len(returns) else 0.0
    sharpe = (
        mean_return / float(standard_deviation) * math.sqrt(periods_per_year)
        if len(returns) > 1 and standard_deviation > 0 else 0.0
    )
    sortino = (
        mean_return / downside_deviation * math.sqrt(periods_per_year)
        if downside_deviation > 0 else 0.0
    )
    peak = starting_cash
    max_drawdown = 0.0
    for equity in equity_curve:
        peak = max(peak, float(equity))
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - float(equity)) / peak)

    ending_equity = float(equity_curve[-1]) if equity_curve else starting_cash
    return {
        "starting_equity": starting_cash,
        "ending_equity": ending_equity,
        "net_profit": ending_equity - starting_cash,
        "return_pct": (ending_equity / starting_cash - 1) * 100,
        "benchmark_return_pct": float(benchmark_return_pct),
        "win_rate": len(wins) / len(pnls) * 100 if pnls else 0.0,
        "profit_factor": gross_profit / gross_loss if gross_loss else None,
        "expectancy": sum(pnls) / len(pnls) if pnls else 0.0,
        "average_winning_trade": gross_profit / len(wins) if wins else 0.0,
        "average_losing_trade": sum(losses) / len(losses) if losses else 0.0,
        "maximum_drawdown_pct": max_drawdown * 100,
        "sharpe_ratio": sharpe,
        "sortino_ratio": sortino,
        "trade_count": len(pnls),
        "fees_paid": float(fee_paid),
        "slippage_paid": float(slippage_paid),
    }


def backtest(
    candles,
    signal_fn: Callable[[pd.DataFrame], object],
    starting_cash=100.0,
    limits=RiskLimits(),
    target_r=2.0,
    periods_per_year=365 * 24 * 60,
    warmup_history=None,
):
    """Run a single-position spot-style simulation without same-bar leakage.

    ``signal_fn`` sees candles only through the current close. Its signal is
    eligible to fill at the *next* candle's open. If a candle touches both
    stop and target, the stop is assumed to fill first.
    """
    _finite_positive(starting_cash, "starting_cash")
    _finite_positive(target_r, "target_r")
    _finite_positive(periods_per_year, "periods_per_year")
    validate_risk_limits(limits)
    if not callable(signal_fn):
        raise ValueError("signal_fn must be callable")
    data = validate_ohlcv(candles).copy()
    if len(data) < 2:
        raise ValueError("at least two candles are required")

    cash = float(starting_cash)
    position = None
    pending = None
    trades = []
    equity_curve = [cash]
    total_fees = 0.0
    total_slippage = 0.0
    warmup = None
    if warmup_history is not None:
        warmup = validate_ohlcv(warmup_history).copy()
        if list(warmup.columns) != list(data.columns):
            raise ValueError("warmup and test candles must have matching columns")
        if warmup.index[-1] >= data.index[0]:
            raise ValueError("warmup candles must precede test candles")

    def signal_history(test_end):
        test_history = data.iloc[:test_end].copy()
        if warmup is None:
            return test_history
        return pd.concat([warmup, test_history])

    # A walk-forward signal at the training boundary is eligible at the first
    # test candle's open; without warmup, preserve the single-series behavior.
    first_history = warmup.copy() if warmup is not None else data.iloc[:1].copy()
    first_signal = signal_fn(first_history)
    if first_signal is not None:
        pending = BacktestSignal(
            first_signal.side,
            float(first_signal.stop_distance),
            getattr(first_signal, "strategy", "strategy"),
        )

    def marked_equity(mark):
        if position is None:
            return cash
        direction = 1 if position.side == "long" else -1
        gross = direction * (mark - position.entry_price) * position.quantity
        exit_fee = mark * position.quantity * limits.fee_rate
        return cash + position.entry_notional + gross - exit_fee

    def close_position(reference_price, reason, closed_at):
        nonlocal cash, position, total_fees, total_slippage
        direction = 1 if position.side == "long" else -1
        exit_price = reference_price * (
            1 - direction * limits.slippage_rate
        )
        exit_notional = exit_price * position.quantity
        exit_fee = exit_notional * limits.fee_rate
        gross_pnl = direction * (
            exit_price - position.entry_price
        ) * position.quantity
        net_pnl = gross_pnl - position.entry_fee - exit_fee
        if position.side == "long":
            cash += exit_notional - exit_fee
        else:
            cash += position.entry_notional + gross_pnl - exit_fee
        total_fees += exit_fee
        total_slippage += abs(exit_price - reference_price) * position.quantity
        trades.append({
            "side": position.side,
            "quantity": position.quantity,
            "entry_price": position.entry_price,
            "exit_price": exit_price,
            "gross_pnl": gross_pnl,
            "entry_fee": position.entry_fee,
            "exit_fee": exit_fee,
            "net_pnl": net_pnl,
            "strategy": position.strategy,
            "opened_at": position.opened_at,
            "closed_at": closed_at,
            "reason": reason,
        })
        position = None

    first_test_index = 0 if warmup is not None else 1
    for index in range(first_test_index, len(data)):
        candle = data.iloc[index]
        if pending is not None and position is None:
            reference = float(candle.open)
            side = pending.side
            if side in {"buy", "sell"}:
                sizing = size_position(
                    equity=cash,
                    price=reference,
                    stop_distance=pending.stop_distance,
                    limits=limits,
                    available_cash=cash,
                )
                if sizing["allowed"]:
                    direction = 1 if side == "buy" else -1
                    fill = reference * (
                        1 + direction * limits.slippage_rate
                    )
                    quantity = sizing["quantity"]
                    notional = fill * quantity
                    entry_fee = notional * limits.fee_rate
                    if notional + entry_fee <= cash:
                        cash -= notional + entry_fee
                        total_fees += entry_fee
                        total_slippage += abs(fill - reference) * quantity
                        stop = (
                            fill - pending.stop_distance if side == "buy"
                            else fill + pending.stop_distance
                        )
                        target_distance = pending.stop_distance * target_r
                        target = (
                            fill + target_distance if side == "buy"
                            else fill - target_distance
                        )
                        position = _Position(
                            "long" if side == "buy" else "short",
                            quantity, fill, notional, entry_fee,
                            stop, target, data.index[index], pending.strategy,
                        )
            pending = None

        if position is not None:
            reason, exit_reference = _exit_reason(position, candle)
            if reason:
                close_position(exit_reference, reason, data.index[index])

        equity_curve.append(marked_equity(float(candle.close)))
        if position is None and index < len(data) - 1:
            signal = signal_fn(signal_history(index + 1))
            if signal is not None:
                pending = BacktestSignal(
                    signal.side,
                    float(signal.stop_distance),
                    getattr(signal, "strategy", "strategy"),
                )

    if position is not None:
        last = data.iloc[-1]
        close_position(float(last.close), "end_of_data", data.index[-1])
        equity_curve[-1] = cash

    closes = data["close"]
    benchmark_return = (
        (float(closes.iloc[-1]) / float(closes.iloc[0]) - 1) * 100
    )
    metrics = performance_metrics(
        trades, equity_curve, starting_cash, total_fees, total_slippage,
        benchmark_return_pct=benchmark_return,
        periods_per_year=periods_per_year,
    )
    return {
        "metrics": metrics,
        "trades": trades,
        "equity_curve": equity_curve,
    }


def chronological_splits(length, train_size, test_size, step=None):
    """Return expanding-window train/test index ranges in chronological order."""
    for name, value in (("length", length), ("train_size", train_size),
                        ("test_size", test_size)):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    step = test_size if step is None else step
    if isinstance(step, bool) or not isinstance(step, int) or step <= 0:
        raise ValueError("step must be a positive integer")
    if train_size + test_size > length:
        raise ValueError("not enough candles for a train/test split")
    splits = []
    train_end = train_size
    while train_end + test_size <= length:
        splits.append((slice(0, train_end), slice(train_end, train_end + test_size)))
        train_end += step
    return splits


def walk_forward(
    candles,
    strategy_factory,
    train_size,
    test_size,
    step=None,
    starting_cash=100.0,
    limits=RiskLimits(),
    target_r=2.0,
    periods_per_year=365 * 24 * 60,
):
    """Fit on each expanding train window and evaluate only its next test fold.

    ``strategy_factory`` receives a copy of the training candles and must
    return a signal callback. Test folds are disjoint and compounded in time.
    """
    data = validate_ohlcv(candles).copy()
    splits = chronological_splits(len(data), train_size, test_size, step)
    if test_size < 2:
        raise ValueError("test_size must be at least two candles")
    if step is not None and step < test_size:
        raise ValueError("walk-forward test folds must not overlap")
    if not callable(strategy_factory):
        raise ValueError("strategy_factory must be callable")
    if not splits:
        raise ValueError("no walk-forward test folds available")
    _finite_positive(starting_cash, "starting_cash")

    folds = []
    trades = []
    equity_curve = [float(starting_cash)]
    current_cash = float(starting_cash)
    total_fees = 0.0
    total_slippage = 0.0
    benchmark_closes = []
    for train_slice, test_slice in splits:
        train = data.iloc[train_slice].copy()
        test = data.iloc[test_slice].copy()
        signal_fn = strategy_factory(train)
        result = backtest(
            test,
            signal_fn,
            starting_cash=current_cash,
            limits=limits,
            target_r=target_r,
            periods_per_year=periods_per_year,
            warmup_history=train,
        )
        metrics = result["metrics"]
        folds.append({
            "train_end": train.index[-1],
            "test_start": test.index[0],
            "test_end": test.index[-1],
            "metrics": metrics,
        })
        trades.extend(result["trades"])
        equity_curve.extend(result["equity_curve"][1:])
        current_cash = metrics["ending_equity"]
        total_fees += metrics["fees_paid"]
        total_slippage += metrics["slippage_paid"]
        benchmark_closes.extend(test["close"].astype(float).tolist())

    benchmark_return = (
        (benchmark_closes[-1] / benchmark_closes[0] - 1) * 100
    )
    metrics = performance_metrics(
        trades,
        equity_curve,
        starting_cash,
        total_fees,
        total_slippage,
        benchmark_return_pct=benchmark_return,
        periods_per_year=periods_per_year,
    )
    return {"metrics": metrics, "folds": folds, "trades": trades,
            "equity_curve": equity_curve}


def parameter_sensitivity(
    candles,
    signal_factory,
    parameter_sets,
    starting_cash=100.0,
    limits=RiskLimits(),
    target_r=2.0,
    periods_per_year=365 * 24 * 60,
):
    """Evaluate supplied parameter sets without selecting a presumed winner."""
    if not callable(signal_factory):
        raise ValueError("signal_factory must be callable")
    data = validate_ohlcv(candles).copy()
    _finite_positive(starting_cash, "starting_cash")
    _finite_positive(target_r, "target_r")
    _finite_positive(periods_per_year, "periods_per_year")
    validate_risk_limits(limits)
    reports = []
    for parameters in parameter_sets:
        if not isinstance(parameters, dict):
            raise ValueError("each parameter set must be a mapping")
        signal_fn = signal_factory(**parameters)
        result = backtest(
            data,
            signal_fn,
            starting_cash=starting_cash,
            limits=limits,
            target_r=target_r,
            periods_per_year=periods_per_year,
        )
        reports.append({
            "parameters": dict(parameters),
            "metrics": result["metrics"],
        })
    return reports
