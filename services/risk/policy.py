"""Risk limits.

The platform policy is set by the operator. A user may ask for stricter limits; asking for looser ones has
no effect. No agent, strategy, or AI model can change either.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, replace
from typing import Any

from core.exceptions import ConfigurationError, InvalidRequestError


@dataclass(frozen=True)
class RiskPolicy:
    # Loss limits, as fractions of account equity.
    max_risk_per_trade_pct: float = 0.02
    max_open_risk_pct: float = 0.06
    max_daily_loss_pct: float = 0.05
    max_total_drawdown_pct: float = 0.10

    # Size limits.
    max_order_value_multiple: float = 15.0
    max_gross_exposure_multiple: float = 30.0
    max_margin_use_pct: float = 0.90
    max_symbol_exposure_pct: float = 0.30
    max_sector_exposure_pct: float = 0.60
    max_total_exposure_lots: float = 5.0
    #: One country other than the account's own, and everything priced in another currency.
    max_country_exposure_pct: float = 0.40
    max_foreign_currency_pct: float = 0.60
    #: Holdings that have moved together with the instrument being bought.
    max_correlated_exposure_pct: float = 0.60
    correlation_threshold: float = 0.70
    #: What one very bad day, or an opening gap past every stop, would cost.
    max_gap_loss_pct: float = 0.25
    #: Share of the money in all of a person's broker accounts that is at one broker.
    max_broker_share_pct: float = 1.0

    # Counts.
    max_open_positions: int = 10
    max_same_currency_positions: int = 3
    max_orders_per_hour: int = 20
    max_orders_per_day: int = 60
    max_strategy_orders_per_hour: int = 10
    max_losing_streak: int = 5
    duplicate_window_seconds: int = 3

    # Market conditions.
    max_signal_age_seconds: int = 300
    max_spread_pct: float = 0.02
    max_spread_multiple: float = 10.0
    max_participation_pct: float = 0.05
    max_annual_volatility: float = 2.50
    max_volatility_ratio: float = 4.0
    max_price_jump_pct: float = 0.20
    max_price_jump_sigmas: float = 10.0

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ConfigurationError(f"Risk limit {item.name} must be a positive number.")
        for name, ceiling in _HARD_CEILINGS.items():
            if getattr(self, name) > ceiling:
                raise ConfigurationError(f"Risk limit {name} cannot be above {ceiling:g}.")

    def tightened(self, overrides: Mapping[str, Any]) -> RiskPolicy:
        """Apply a user's limits. Each one can only make the policy stricter.

        Every limit here is a maximum, so stricter means smaller. ``duplicate_window_seconds`` is the exception:
        a longer window blocks more.
        """
        changes: dict[str, Any] = {}
        for name, raw in overrides.items():
            current = getattr(self, name, None)
            if current is None:
                continue
            value = type(current)(raw)
            changes[name] = max(current, value) if name in _LARGER_IS_STRICTER else min(current, value)
        return replace(self, **changes) if changes else self

    def loosened_by(self, other: RiskPolicy) -> list[str]:
        """The limits that would be less strict under ``other``."""
        found = []
        for item in fields(self):
            mine, theirs = getattr(self, item.name), getattr(other, item.name)
            if theirs < mine if item.name in _LARGER_IS_STRICTER else theirs > mine:
                found.append(item.name)
        return found

    def as_dict(self) -> dict[str, float]:
        return asdict(self)

    @classmethod
    def from_json(cls, raw: str) -> RiskPolicy:
        """Operator overrides from ``APEX_RISK_POLICY``, for example ``{"max_open_positions": 5}``."""
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise ConfigurationError("APEX_RISK_POLICY must be a JSON object.") from exc
        if not isinstance(data, dict):
            raise ConfigurationError("APEX_RISK_POLICY must be a JSON object.")
        try:
            return replace(cls(), **validate_limits(data))  # type: ignore[arg-type]
        except InvalidRequestError as exc:
            raise ConfigurationError(f"APEX_RISK_POLICY: {exc.message}") from exc


_LARGER_IS_STRICTER = frozenset({"duplicate_window_seconds"})

#: No configuration can go beyond these.
_HARD_CEILINGS: dict[str, float] = {
    "max_risk_per_trade_pct": 0.10,
    "max_open_risk_pct": 0.30,
    "max_daily_loss_pct": 0.25,
    "max_total_drawdown_pct": 0.50,
    "max_gross_exposure_multiple": 50.0,
    "max_margin_use_pct": 1.0,
    "max_symbol_exposure_pct": 1.0,
    "max_sector_exposure_pct": 1.0,
    "max_country_exposure_pct": 1.0,
    "max_foreign_currency_pct": 1.0,
    "max_correlated_exposure_pct": 1.0,
    "correlation_threshold": 1.0,
    "max_gap_loss_pct": 0.50,
    "max_broker_share_pct": 1.0,
    "max_signal_age_seconds": 86_400,
}


def validate_limits(data: Mapping[str, Any]) -> dict[str, float | int]:
    """Check names and types of limits supplied from outside."""
    known = {f.name: f.type for f in fields(RiskPolicy)}
    out: dict[str, float | int] = {}
    for name, raw in data.items():
        if name not in known:
            raise InvalidRequestError(f"Unknown risk limit '{str(name)[:60]}'.")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw <= 0:
            raise InvalidRequestError(f"Risk limit {name} must be a positive number.")
        if known[name] == "int":
            if float(raw) != int(raw):
                raise InvalidRequestError(f"Risk limit {name} must be a whole number.")
            out[name] = int(raw)
        else:
            out[name] = float(raw)
    return out
