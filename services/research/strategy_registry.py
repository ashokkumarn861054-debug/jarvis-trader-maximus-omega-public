"""Strategy Registry, Multi-Strategy Comparison, and Performance Attribution Engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from core.contracts.schemas import BacktestRequest, OHLCVCandle
from services.research.backtester import run_backtest

StrategyId = Literal["ema_crossover", "rsi_mean_reversion", "breakout_atr"]


@dataclass(frozen=True)
class StrategyDefinition:
    strategy_id: StrategyId
    name: str
    category: str
    description: str
    default_risk_per_trade_pct: float = 0.01


class StrategyComparisonEntry(BaseModel):
    strategy_id: str
    name: str
    oos_return_pct: float
    oos_sharpe: float
    oos_max_drawdown_pct: float
    oos_win_rate: float
    oos_profit_factor: float
    oos_trades: int


class StrategyComparisonReport(BaseModel):
    instrument: str
    timeframe: str
    best_risk_adjusted_strategy: str
    entries: list[StrategyComparisonEntry]
    disclaimer: str = (
        "Out-of-sample comparison uses deterministic fixture OHLCV and modeled transaction costs; "
        "past simulated metrics never guarantee future performance."
    )


class StrategyRegistry:
    """Central registry for deterministic trading strategies."""

    def __init__(self) -> None:
        self._strategies: dict[StrategyId, StrategyDefinition] = {
            "ema_crossover": StrategyDefinition(
                "ema_crossover",
                "EMA 10/25 Trend Crossover",
                "trend_following",
                "Captures directional momentum via fast/slow EMA alignment with ATR stop sizing.",
            ),
            "rsi_mean_reversion": StrategyDefinition(
                "rsi_mean_reversion",
                "Wilder RSI(14) Mean Reversion",
                "mean_reversion",
                "Fades short-term overextended RSI(14) extremes with strict ATR risk caps.",
            ),
            "breakout_atr": StrategyDefinition(
                "breakout_atr",
                "10-Bar Channel ATR Breakout",
                "breakout",
                "Enters range breakouts above/below 10-bar Donchian extremes with ATR stops.",
            ),
        }

    def list_strategies(self) -> list[dict[str, object]]:
        return [
            {
                "strategy_id": s.strategy_id,
                "name": s.name,
                "category": s.category,
                "description": s.description,
                "default_risk_per_trade_pct": s.default_risk_per_trade_pct,
            }
            for s in self._strategies.values()
        ]

    def compare_all(self, instrument: str, timeframe: str, candles: list[OHLCVCandle]) -> StrategyComparisonReport:
        entries: list[StrategyComparisonEntry] = []
        for sid, sdef in self._strategies.items():
            rep = run_backtest(
                BacktestRequest(
                    instrument=instrument,
                    timeframe=timeframe,
                    strategy=sid,
                    risk_per_trade_pct=sdef.default_risk_per_trade_pct,
                ),
                candles,
            )
            oos = rep.out_of_sample
            entries.append(
                StrategyComparisonEntry(
                    strategy_id=sid,
                    name=sdef.name,
                    oos_return_pct=oos.return_pct,
                    oos_sharpe=oos.sharpe_ratio,
                    oos_max_drawdown_pct=oos.max_drawdown_pct,
                    oos_win_rate=oos.win_rate,
                    oos_profit_factor=oos.profit_factor,
                    oos_trades=oos.total_trades,
                )
            )
        entries.sort(key=lambda e: (e.oos_sharpe, -e.oos_max_drawdown_pct), reverse=True)
        return StrategyComparisonReport(
            instrument=instrument.upper(),
            timeframe=timeframe.upper(),
            best_risk_adjusted_strategy=entries[0].strategy_id,
            entries=entries,
        )
