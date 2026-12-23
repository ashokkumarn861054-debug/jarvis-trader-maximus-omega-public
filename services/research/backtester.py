"""Zero-lookahead backtesting, out-of-sample, and walk-forward strategy research engine."""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime

import numpy as np
import pandas as pd

from adapters.forex.registry import FOREX_INSTRUMENTS
from core.contracts.schemas import BacktestMetrics, BacktestReport, BacktestRequest, OHLCVCandle
from core.exceptions import InsufficientDataError
from services.quantitative.indicators import candles_to_dataframe, compute_atr, compute_ema, compute_rsi_wilder


def _simulate_slice(
    df: pd.DataFrame,
    strategy: str,
    pip_size: float,
    initial_capital: float,
    risk_per_trade_pct: float,
    spread_pips: float,
    slippage_pips: float,
    commission_per_lot: float,
) -> BacktestMetrics:
    """Bar-by-bar zero-lookahead simulation: signal at close[i], fill at open[i+1]."""
    if len(df) < 35:
        return BacktestMetrics(
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
            win_rate=0.0,
            net_profit=0.0,
            return_pct=0.0,
            max_drawdown_pct=0.0,
            expectancy=0.0,
            profit_factor=0.0,
            sharpe_ratio=0.0,
            sortino_ratio=0.0,
            avg_trade_duration_bars=0.0,
            exposure_pct=0.0,
        )

    close = df["close"]
    ema_fast = compute_ema(close, 10)
    ema_slow = compute_ema(close, 25)
    rsi = compute_rsi_wilder(close, 14)
    atr = compute_atr(df, 14)

    equity = initial_capital
    peak = initial_capital
    max_dd = 0.0
    trade_pnls: list[float] = []
    durations: list[int] = []
    bars_in_market = 0

    pos_side = 0  # +1 long, -1 short, 0 flat
    entry_price = 0.0
    entry_bar = 0
    stop_dist = 0.0
    lots = 0.1
    total_cost_pips = spread_pips + slippage_pips

    for i in range(26, len(df) - 1):
        # Evaluate signal using ONLY data up to bar i (strictly no lookahead)
        ef, es = ema_fast.iloc[i], ema_slow.iloc[i]
        r_val, a_val = rsi.iloc[i], atr.iloc[i]
        if pd.isna(ef) or pd.isna(es) or pd.isna(r_val) or pd.isna(a_val) or a_val <= 0:
            continue

        signal = 0
        if strategy == "ema_crossover":
            signal = 1 if ef > es else -1
        elif strategy == "rsi_mean_reversion":
            if r_val < 38.0:
                signal = 1
            elif r_val > 62.0:
                signal = -1
        elif strategy == "breakout_atr":
            prev_high = float(df["high"].iloc[i - 10 : i].max())
            prev_low = float(df["low"].iloc[i - 10 : i].min())
            if close.iloc[i] > prev_high:
                signal = 1
            elif close.iloc[i] < prev_low:
                signal = -1

        next_open = float(df["open"].iloc[i + 1])
        next_high = float(df["high"].iloc[i + 1])
        next_low = float(df["low"].iloc[i + 1])

        if pos_side != 0:
            bars_in_market += 1
            exit_hit = False
            exit_price = next_open
            if pos_side == 1:
                if next_low <= entry_price - stop_dist:
                    exit_price = entry_price - stop_dist
                    exit_hit = True
                elif next_high >= entry_price + 1.8 * stop_dist:
                    exit_price = entry_price + 1.8 * stop_dist
                    exit_hit = True
                elif signal == -1:
                    exit_hit = True
            else:
                if next_high >= entry_price + stop_dist:
                    exit_price = entry_price + stop_dist
                    exit_hit = True
                elif next_low <= entry_price - 1.8 * stop_dist:
                    exit_price = entry_price - 1.8 * stop_dist
                    exit_hit = True
                elif signal == 1:
                    exit_hit = True

            if exit_hit:
                raw_pips = ((exit_price - entry_price) / pip_size) * pos_side
                net_pips = raw_pips - total_cost_pips
                pnl = net_pips * 10.0 * lots - commission_per_lot * lots
                equity += pnl
                peak = max(peak, equity)
                dd = (peak - equity) / max(peak, 1e-9)
                max_dd = max(max_dd, dd)
                trade_pnls.append(pnl)
                durations.append(max(1, (i + 1) - entry_bar))
                pos_side = 0

        if pos_side == 0 and signal != 0 and equity > 0:
            pos_side = signal
            entry_price = next_open + (total_cost_pips * pip_size * 0.5 * pos_side)
            entry_bar = i + 1
            stop_dist = max(float(a_val) * 1.5, pip_size * 5.0)
            sl_pips = stop_dist / pip_size
            risk_usd = equity * risk_per_trade_pct
            lots = round(max(0.01, min(5.0, risk_usd / max(sl_pips * 10.0, 1.0))), 2)

    total = len(trade_pnls)
    wins = [p for p in trade_pnls if p > 0]
    losses = [p for p in trade_pnls if p <= 0]
    net_profit = round(equity - initial_capital, 2)
    ret_pct = round((net_profit / initial_capital) * 100.0, 2)
    win_rate = round(len(wins) / total, 4) if total else 0.0
    expectancy = round(sum(trade_pnls) / total, 2) if total else 0.0
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (
        round(gross_win / gross_loss, 3) if gross_loss > 0 else (round(gross_win, 3) if gross_win > 0 else 0.0)
    )

    sharpe = 0.0
    sortino = 0.0
    if total >= 2:
        arr = np.array(trade_pnls, dtype=float) / initial_capital
        std = float(arr.std(ddof=1))
        if std > 1e-12:
            sharpe = round(float(arr.mean() / std * math.sqrt(total)), 3)
        downside = arr[arr < 0]
        if len(downside) >= 2:
            dstd = float(downside.std(ddof=1))
            if dstd > 1e-12:
                sortino = round(float(arr.mean() / dstd * math.sqrt(total)), 3)

    return BacktestMetrics(
        total_trades=total,
        winning_trades=len(wins),
        losing_trades=len(losses),
        win_rate=win_rate,
        net_profit=net_profit,
        return_pct=ret_pct,
        max_drawdown_pct=round(max_dd * 100.0, 2),
        expectancy=expectancy,
        profit_factor=profit_factor,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        avg_trade_duration_bars=round(sum(durations) / len(durations), 2) if durations else 0.0,
        exposure_pct=round((bars_in_market / max(len(df), 1)) * 100.0, 2),
    )


def run_backtest(request: BacktestRequest, candles: list[OHLCVCandle]) -> BacktestReport:
    """Run in-sample, out-of-sample, and walk-forward validation with zero lookahead."""
    df = candles_to_dataframe(candles)
    if len(df) < 120:
        raise InsufficientDataError("Backtesting requires at least 120 OHLCV candles.")

    spec = FOREX_INSTRUMENTS.get(request.instrument.upper())
    pip_size = spec.pip_size if spec else 0.0001

    split_idx = int(len(df) * request.in_sample_ratio)
    is_df = df.iloc[:split_idx].reset_index(drop=True)
    oos_df = df.iloc[split_idx:].reset_index(drop=True)

    is_metrics = _simulate_slice(
        is_df,
        request.strategy,
        pip_size,
        request.initial_capital,
        request.risk_per_trade_pct,
        request.spread_pips,
        request.slippage_pips,
        request.commission_per_lot,
    )
    oos_metrics = _simulate_slice(
        oos_df,
        request.strategy,
        pip_size,
        request.initial_capital,
        request.risk_per_trade_pct,
        request.spread_pips,
        request.slippage_pips,
        request.commission_per_lot,
    )

    fold_size = len(df) // request.walk_forward_folds
    wf_results: list[BacktestMetrics] = []
    for k in range(request.walk_forward_folds):
        sub = df.iloc[k * fold_size : (k + 1) * fold_size].reset_index(drop=True)
        wf_results.append(
            _simulate_slice(
                sub,
                request.strategy,
                pip_size,
                request.initial_capital,
                request.risk_per_trade_pct,
                request.spread_pips,
                request.slippage_pips,
                request.commission_per_lot,
            )
        )

    # Simple volatility/trend regime counts across bars
    rets = df["close"].pct_change().dropna()
    vol_med = float(rets.abs().median()) if not rets.empty else 0.0
    high_vol_bars = int((rets.abs() > vol_med * 1.5).sum())
    low_vol_bars = int(len(rets) - high_vol_bars)

    return BacktestReport(
        run_id=f"bt_{uuid.uuid4().hex[:14]}",
        instrument=request.instrument.upper(),
        timeframe=request.timeframe.upper(),
        strategy=request.strategy,
        in_sample=is_metrics,
        out_of_sample=oos_metrics,
        walk_forward_folds=wf_results,
        regime_breakdown={"high_volatility_bars": high_vol_bars, "normal_or_low_vol_bars": low_vol_bars},
        assumptions=[
            (
                f"Spread={request.spread_pips} pips, Slippage={request.slippage_pips} pips, "
                f"Commission=${request.commission_per_lot}/lot."
            ),
            "Signals evaluated on bar close[i] and filled on bar open[i+1] (zero lookahead).",
            f"Position sizing capped at {request.risk_per_trade_pct * 100:.2f}% equity risk per trade.",
        ],
        limitations=[
            "Deterministic fixture OHLCV series does not capture real-world liquidity gaps or news spikes.",
            "Single-timeframe fill model assumes stop-loss and take-profit execute at modeled prices.",
        ],
        created_at=datetime.now(UTC),
    )
