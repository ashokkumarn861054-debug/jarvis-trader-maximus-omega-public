"""Options and bonds: standard formulas with their assumptions stated."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from scipy import optimize, stats

from core.exceptions import InvalidRequestError


@dataclass(frozen=True)
class OptionValue:
    """European option under Black-Scholes-Merton: constant volatility, no jumps, a continuous yield."""

    price: float
    delta: float
    gamma: float
    vega: float
    theta: float
    rho: float

    def as_dict(self) -> dict[str, float]:
        return dict(self.__dict__)


def black_scholes(
    spot: float,
    strike: float,
    years: float,
    volatility: float,
    *,
    rate: float = 0.0,
    dividend_yield: float = 0.0,
    is_call: bool = True,
) -> OptionValue:
    """``vega`` and ``rho`` are per 1.00 change, ``theta`` per year."""
    if min(spot, strike) <= 0 or years < 0 or volatility < 0:
        raise InvalidRequestError("Spot and strike must be positive; time and volatility cannot be negative.")
    sign = 1.0 if is_call else -1.0
    discount, carry = math.exp(-rate * years), math.exp(-dividend_yield * years)
    spread = volatility * math.sqrt(years)
    if spread == 0:
        intrinsic = max(0.0, sign * (spot * carry - strike * discount))
        inside = sign * (spot * carry - strike * discount) > 0
        return OptionValue(intrinsic, sign * carry if inside else 0.0, 0.0, 0.0, 0.0, 0.0)
    d1 = (math.log(spot / strike) + (rate - dividend_yield + volatility**2 / 2) * years) / spread
    d2 = d1 - spread
    n1, n2 = float(stats.norm.cdf(sign * d1)), float(stats.norm.cdf(sign * d2))
    density = float(stats.norm.pdf(d1))
    theta = (
        -spot * carry * density * volatility / (2 * math.sqrt(years))
        - sign * rate * strike * discount * n2
        + sign * dividend_yield * spot * carry * n1
    )
    return OptionValue(
        price=sign * (spot * carry * n1 - strike * discount * n2),
        delta=sign * carry * n1,
        gamma=carry * density / (spot * spread),
        vega=spot * carry * density * math.sqrt(years),
        theta=theta,
        rho=sign * strike * years * discount * n2,
    )


def implied_volatility(
    price: float,
    spot: float,
    strike: float,
    years: float,
    *,
    rate: float = 0.0,
    dividend_yield: float = 0.0,
    is_call: bool = True,
) -> float:
    """The volatility that explains a market price. Raises when no volatility can."""
    if years <= 0:
        raise InvalidRequestError("An expired option has no implied volatility.")

    def gap(volatility: float) -> float:
        value = black_scholes(
            spot, strike, years, volatility, rate=rate, dividend_yield=dividend_yield, is_call=is_call
        )
        return value.price - price

    if gap(1e-6) > 1e-9 or gap(10.0) < 0:
        raise InvalidRequestError("This price is outside what any volatility can explain.")
    return float(optimize.brentq(gap, 1e-6, 10.0, xtol=1e-10))


@dataclass(frozen=True)
class OptionLeg:
    is_call: bool
    strike: float
    quantity: float
    premium: float


def option_payoff(legs: list[OptionLeg], spots: list[float]) -> list[float]:
    """Profit at expiry for each final price, before charges."""
    out = []
    for spot in spots:
        total = 0.0
        for leg in legs:
            value = max(0.0, spot - leg.strike) if leg.is_call else max(0.0, leg.strike - spot)
            total += leg.quantity * (value - leg.premium)
        out.append(total)
    return out


def payoff_summary(legs: list[OptionLeg], spot: float) -> dict[str, Any]:
    """Largest profit and loss at expiry and the prices where the result is zero."""
    if not legs:
        raise InvalidRequestError("Give at least one option leg.")
    points = sorted({0.0, *(leg.strike for leg in legs), max(leg.strike for leg in legs) * 3 + spot})
    values = option_payoff(legs, points)
    upside = sum(leg.quantity for leg in legs if leg.is_call)
    crossings = []
    for (a, va), (b, vb) in zip(
        zip(points, values, strict=True), list(zip(points, values, strict=True))[1:], strict=False
    ):
        if va == 0:
            crossings.append(a)
        elif va * vb < 0:
            crossings.append(a - va * (b - a) / (vb - va))
    return {
        "maximum_profit": None if upside > 0 else max(values),
        "maximum_loss": None if upside < 0 else -min(values),
        "break_even": [round(c, 6) for c in crossings],
        "unlimited_profit": upside > 0,
        "unlimited_loss": upside < 0,
        "net_premium": sum(leg.quantity * leg.premium for leg in legs),
    }


def futures_fair_value(spot: float, years: float, rate: float, income_yield: float = 0.0) -> float:
    return spot * math.exp((rate - income_yield) * years)


def implied_carry(spot: float, future: float, years: float) -> float:
    """Annual rate implied by the gap between a future and its spot price."""
    if min(spot, future, years) <= 0:
        raise InvalidRequestError("Spot, future, and time must be positive.")
    return math.log(future / spot) / years


# Bonds ----------------------------------------------------------------------------------------------------


def bond_price(face: float, coupon_rate: float, yield_rate: float, years: float, frequency: int = 2) -> float:
    """Price on a coupon date with a whole number of periods left."""
    periods = round(years * frequency)
    if periods < 1 or frequency < 1 or face <= 0:
        raise InvalidRequestError("A bond needs a positive face value and at least one period.")
    coupon, step = face * coupon_rate / frequency, 1.0 + yield_rate / frequency
    if step <= 0:
        raise InvalidRequestError("The yield is too negative to price this bond.")
    return sum(coupon / step**k for k in range(1, periods + 1)) + face / step**periods


def bond_yield(price: float, face: float, coupon_rate: float, years: float, frequency: int = 2) -> float:
    def gap(y: float) -> float:
        return bond_price(face, coupon_rate, y, years, frequency) - price

    low, high = -0.5, 2.0
    if gap(low) < 0 or gap(high) > 0:
        raise InvalidRequestError("No yield between -50% and 200% explains this price.")
    return float(optimize.brentq(gap, low, high, xtol=1e-12))


def bond_risk(face: float, coupon_rate: float, yield_rate: float, years: float, frequency: int = 2) -> dict[str, float]:
    """Price, modified duration, convexity, and the price change for one basis point."""
    price = bond_price(face, coupon_rate, yield_rate, years, frequency)
    periods, coupon, step = round(years * frequency), face * coupon_rate / frequency, 1.0 + yield_rate / frequency
    flows = [(k, coupon + (face if k == periods else 0.0)) for k in range(1, periods + 1)]
    macaulay = sum(k / frequency * cash / step**k for k, cash in flows) / price
    convexity = sum(k * (k + 1) * cash / step ** (k + 2) for k, cash in flows) / (price * frequency**2)
    modified = macaulay / step
    return {
        "price": price,
        "macaulay_duration": macaulay,
        "modified_duration": modified,
        "convexity": convexity,
        "price_change_per_basis_point": modified * price * 0.0001,
    }


def curve_shape(yields: dict[float, float]) -> dict[str, Any]:
    """Slope and curvature of a yield curve given as maturity in years to yield."""
    if len(yields) < 2:
        raise InvalidRequestError("A curve needs at least two maturities.")
    maturities = sorted(yields)
    short, long = maturities[0], maturities[-1]
    slope = yields[long] - yields[short]
    middle = min(maturities, key=lambda m: abs(m - 5.0))
    curvature = 2 * yields[middle] - yields[short] - yields[long] if middle not in (short, long) else None
    return {
        "short_maturity": short,
        "long_maturity": long,
        "slope": slope,
        "curvature": curvature,
        "inverted": slope < 0,
        "shape": "inverted" if slope < -0.001 else "flat" if abs(slope) <= 0.001 else "upward",
    }
