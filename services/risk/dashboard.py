"""The risk page: what the open positions could lose, measured several ways.

Each part is worked out on its own. When one lacks data it says so, and the others still appear.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np

from core.contracts.market import CandleSeries, FloatArray
from core.contracts.schemas import OrderSide
from core.contracts.vocabulary import Timeframe
from core.exceptions import ApexError
from core.observability import carry
from services.execution.paper import PaperTradingEngine
from services.market_data.service import MarketDataService
from services.risk.analytics import Holding, concentration, correlation_risk, exit_time, exposure, stress, value_at_risk
from services.risk.authority import AccountState

_HISTORY_DAYS = 260


def holdings_from(state: AccountState) -> list[Holding]:
    """Open positions as signed values in the account's currency. Waiting orders are not included."""
    return [
        Holding(
            symbol=p.symbol,
            value=p.notional if p.side is OrderSide.BUY else -p.notional,
            market=p.market.value,
            currency=p.quote_currency or state.currency,
            issuer=p.issuer or p.symbol,
            sector=p.sector,
            quantity=p.quantity if p.side is OrderSide.BUY else -p.quantity,
        )
        for p in state.positions
        if p.filled
    ]


def _part(action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return {"available": True, **action()}
    except ApexError as exc:
        return {"available": False, "reason": exc.message}


class RiskDashboard:
    def __init__(self, market_data: MarketDataService, paper: PaperTradingEngine) -> None:
        self._md = market_data
        self._paper = paper

    def histories(self, symbols: list[str], *, simulated: bool) -> tuple[dict[str, CandleSeries], dict[str, str]]:
        found: dict[str, CandleSeries] = {}
        problems: dict[str, str] = {}

        def load(symbol: str) -> None:
            try:
                found[symbol] = self._md.get_candles(symbol, Timeframe.D1, _HISTORY_DAYS, simulated_only=simulated)
            except ApexError as exc:
                problems[symbol] = exc.message

        if symbols:
            with ThreadPoolExecutor(max_workers=min(6, len(symbols))) as pool:
                list(pool.map(carry(load), symbols))
        return found, problems

    def report(self, user_id: str) -> dict[str, Any]:
        state = self._paper.reports.account_state(user_id)
        limits = self._paper.user_limits(user_id)
        holdings = holdings_from(state)
        simulated = state.price_kinds == frozenset({True})
        series, problems = self.histories(sorted({h.symbol for h in holdings}), simulated=simulated)
        returns: dict[str, FloatArray] = {
            s: np.asarray(np.diff(np.log(c.closes)), dtype=np.float64) for s, c in series.items() if len(c) > 1
        }
        volume = {s: float(np.mean(c.volumes[-20:])) for s, c in series.items() if c.has_volume and len(c) >= 20}
        equity = state.equity
        open_risk = sum(
            p.risk_to_stop if p.risk_to_stop is not None else p.notional for p in state.positions if p.filled
        )
        peak = max(state.peak_equity, equity)
        loss_today = max(0.0, state.day_start_equity - equity)
        usable = equity > 0 and not state.unpriced_symbols
        usage = (
            {
                "daily_loss": {
                    "used": round(loss_today / max(state.day_start_equity, 1e-9), 4),
                    "limit": limits.max_daily_loss_pct,
                },
                "drawdown": {"used": round(1.0 - equity / peak, 4), "limit": limits.max_total_drawdown_pct},
                "open_risk": {"used": round(open_risk / equity, 4), "limit": limits.max_open_risk_pct},
                "open_positions": {
                    "used": len(state.positions),
                    "limit": limits.max_open_positions,
                },
            }
            if usable
            else {}
        )
        return {
            "account_currency": state.currency,
            "equity": round(equity, 2) if usable else None,
            "emergency_stop": state.emergency_stop,
            "reconciled": state.reconciled,
            "positions": len(holdings),
            "unpriced_symbols": list(state.unpriced_symbols),
            "stale_symbols": list(state.stale_symbols),
            "simulated": simulated and bool(holdings),
            "limit_usage": usage,
            "exposure": _part(lambda: exposure(holdings, equity)),
            "concentration": _part(lambda: concentration(holdings, equity)),
            "value_at_risk": _part(lambda: value_at_risk(holdings, equity, returns)),
            "correlation": _part(lambda: correlation_risk(holdings, returns)),
            "stress": _part(lambda: stress(holdings, equity, loss_limit=limits.max_total_drawdown_pct)),
            "exit_time": _part(lambda: exit_time(holdings, volume)),
            "history_problems": problems,
            "note": "These figures describe past price moves and round-number scenarios. Real losses can be larger.",
        }
