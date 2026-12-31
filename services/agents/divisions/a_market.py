"""Division A: what is happening across markets."""

from __future__ import annotations

import math

import numpy as np
from pydantic import Field

from core.contracts.vocabulary import EvidenceLabel
from core.exceptions import InsufficientDataError, NoMarketDataError
from services.agents.framework import (
    AgentContext,
    AgentOutput,
    AgentParams,
    Division,
    Need,
    NeedsInput,
    NotApplicable,
    same_asset,
)
from services.agents.tools import aligned_returns, counted, log_returns, move, move_since, number, percent, squash
from services.markets.instruments import MarketCategory, all_instruments, get_instrument
from services.quantitative import derivatives, statistics, volatility
from services.quantitative.regimes import risk_appetite
from services.research.fundamentals import CurrencyMacroSnapshot, evaluate_fx_fundamentals

A = Division("A")
_GROUP = (Need.BARS, Need.GROUP)

#: One liquid stand-in for each kind of asset.
_WORLD = {
    "Indian shares": "NIFTY50",
    "US shares": "SPY",
    "US bonds": "TLT",
    "Gold": "GLD",
    "Oil": "USO",
    "Euro in dollars": "EURUSD",
    "Dollar in rupees": "USDINR",
    "Bitcoin": "BTCUSD",
}
#: Which of the stand-ins people buy when they are willing to take risk, and which when they are not.
_RISKY = ("Indian shares", "US shares", "Oil", "Bitcoin")
_SAFE = ("US bonds", "Gold")


@A.agent(
    "global_market_monitoring",
    "Global market monitoring",
    purpose="Shows how the main kinds of assets moved and whether the moves point to risk being taken or avoided.",
    method="Compares the changes of one liquid stand-in for each asset kind over a day, a week, and 30 calendar days, "
    "and the 20-day return of risky stand-ins with safe ones, each in its own volatility",
    needs=(Need.GROUP,),
    outputs={
        "moves": "Change of each asset on its last trading day, over a week, and over 30 calendar days",
        "rising_share": "Share of the assets that rose over 30 days",
        "risk_appetite": "Risky minus safe 20-day return in units of volatility, or none",
        "mood": "risk_on, risk_off, mixed, or none when either side has too few prices",
        "open_now": "Which of these markets are open at this moment",
        "missing": "Assets without prices, with the reason",
    },
    limits=(
        "Each asset kind is one fund, index, or pair, not the whole market.",
        "Calling a market risk-on or risk-off uses a fixed cut-off, which is a convention and not a fitted value.",
    ),
)
def global_market_monitoring(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    found = ctx.group(_WORLD.values(), minimum_bars=35)
    names = {symbol: name for name, symbol in _WORLD.items()}
    # The same calendar days for all: 21 bars are three weeks for Bitcoin, which trades every day, and four for a share.
    newest = max(float(b.epochs[-1]) for b in found.values())
    week, month = newest - 7 * 86_400, newest - 30 * 86_400
    moves = [
        {"asset": names[s], "symbol": s, "day": move(b, 1), "week": move_since(b, week), "month": move_since(b, month)}
        for s, b in found.items()
    ]
    rising = float(np.mean([m["month"] > 0 for m in moves]))  # type: ignore[operator]
    best, worst = max(moves, key=lambda m: m["month"]), min(moves, key=lambda m: m["month"])  # type: ignore[arg-type,return-value]
    returns = {names[s]: log_returns(b) for s, b in found.items()}
    appetite = risk_appetite(
        {n: r for n, r in returns.items() if n in _RISKY}, {n: r for n, r in returns.items() if n in _SAFE}
    )
    mood = None if appetite is None else "risk_on" if appetite >= 1.0 else "risk_off" if appetite <= -1.0 else "mixed"
    leaning = {"risk_on": " Risky assets are beating safe ones.", "risk_off": " Safe assets are beating risky ones."}
    return AgentOutput(
        f"Over 30 days {best['asset']} did best ({percent(best['month'])}) and {worst['asset']} worst "  # type: ignore[arg-type]
        f"({percent(worst['month'])}); {percent(rising, 0)} of {len(moves)} asset kinds rose."  # type: ignore[arg-type]
        + leaning.get(mood or "", ""),
        {
            "moves": moves,
            "rising_share": rising,
            "risk_appetite": appetite,
            "mood": mood,
            "open_now": {names[s]: get_instrument(s).calendar.is_open(ctx.now) for s in found},
            "missing": {names[s]: why for s, why in ctx.missing.items()},
        },
    )


@A.agent(
    "equity_market",
    "Equity market breadth",
    purpose="Checks whether a share market's move is carried by many shares or only a few.",
    method="Counts shares above their 50-day average, new 20-day highs and lows, and the median monthly change",
    needs=_GROUP,
    outputs={
        "market": "The share market that was measured",
        "shares": "How many shares had prices",
        "above_50_day": "Share of them above their 50-day average",
        "new_highs": "Shares at a new 20-day high",
        "new_lows": "Shares at a new 20-day low",
        "median_month": "Median change over 21 days",
    },
    limits=("Uses the large companies this application lists, not every share on the exchange.",),
)
def equity_market(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    home = MarketCategory.INDIAN_EQUITIES
    if ctx.has_instrument and ctx.instrument.category is MarketCategory.GLOBAL_EQUITIES:
        home = MarketCategory.GLOBAL_EQUITIES
    names = [i.symbol for i in all_instruments() if i.category is home and i.sector and not i.symbol.endswith(".BO")]
    found = ctx.group(names, minimum=5, minimum_bars=55)
    above = float(np.mean([s.closes[-1] > s.closes[-50:].mean() for s in found.values()]))
    highs = sum(bool(s.highs[-1] >= s.highs[-20:].max()) for s in found.values())
    lows = sum(bool(s.lows[-1] <= s.lows[-20:].min()) for s in found.values())
    median = float(np.median([move(s, 21) for s in found.values()]))
    return AgentOutput(
        f"{percent(above, 0)} of {len(found)} large shares are above their 50-day average, with {highs} new 20-day "
        f"highs and {lows} new lows.",
        {
            "market": home.value, "shares": len(found), "above_50_day": above, "new_highs": highs, "new_lows": lows,
            "median_month": median,
        },
        stance=squash(2 * (above - 0.5) + (highs - lows) / len(found), 1.0),
        confidence=min(1.0, len(found) / 20) * 0.5,
    )  # fmt: skip


@A.agent(
    "forex_market",
    "Currency strength",
    purpose="Ranks currencies by their own strength instead of looking at one pair at a time.",
    method="Least squares: finds the one strength per currency that best explains the moves of all pairs together",
    needs=(Need.GROUP,),
    outputs={
        "strength": "Change of each currency against the average of the others over 21 trading days",
        "strongest": "Strongest currency",
        "weakest": "Weakest currency",
        "misfit": "How badly the strengths explain the pairs; near zero is good",
    },
    limits=("Needs at least four pairs that connect the currencies.",),
)
def forex_market(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    pairs = [i for i in all_instruments() if i.category is MarketCategory.FOREIGN_EXCHANGE and i.base_currency]
    found = ctx.group([p.symbol for p in pairs], minimum=4, minimum_bars=25)
    used = [p for p in pairs if p.symbol in found]
    currencies = sorted({c for p in used for c in (str(p.base_currency), p.quote_currency)})
    design = np.zeros((len(used) + 1, len(currencies)))
    target = np.zeros(len(used) + 1)
    for row, pair in enumerate(used):
        design[row, currencies.index(str(pair.base_currency))] = 1.0
        design[row, currencies.index(pair.quote_currency)] = -1.0
        target[row] = math.log1p(move(found[pair.symbol], 21))
    design[-1] = 1.0  # strengths add up to zero, because only differences can be seen
    solution = np.linalg.lstsq(design, target, rcond=None)[0]
    misfit = float(np.sqrt(np.mean((design @ solution - target) ** 2)))
    strength = dict(sorted(zip(currencies, solution.tolist(), strict=True), key=lambda kv: -kv[1]))
    first, final = next(iter(strength)), list(strength)[-1]
    stance = None
    if ctx.has_instrument and ctx.instrument.base_currency in strength and ctx.instrument.quote_currency in strength:
        gap = strength[str(ctx.instrument.base_currency)] - strength[ctx.instrument.quote_currency]
        stance = squash(gap, 0.04)
    return AgentOutput(
        f"{first} is the strongest currency over 21 trading days ({percent(strength[first])}) and {final} the weakest "
        f"({percent(strength[final])}).",
        {"strength": strength, "strongest": first, "weakest": final, "misfit": misfit},
        stance=stance,
        confidence=None if stance is None else 0.3,
    )


@A.agent(
    "cryptocurrency_market",
    "Cryptocurrency market",
    purpose="Tells whether bitcoin or the smaller coins lead, and how wild the market is at present.",
    method="Compares each coin's 30-day change and beta with bitcoin's",
    needs=(Need.GROUP,),
    outputs={
        "bitcoin_month": "Bitcoin's change over 30 days",
        "beating_bitcoin": "Share of other coins that beat bitcoin over 30 days",
        "betas": "How much each coin tends to move when bitcoin moves 1%",
        "yearly_volatility": "Bitcoin's volatility over 30 days, as a yearly figure for a market that never closes",
    },
    limits=("Covers only the coins this application lists.",),
)
def cryptocurrency_market(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    found = ctx.group(["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD", "ADAUSD", "DOGEUSD"], minimum_bars=60)
    if "BTCUSD" not in found:
        raise InsufficientDataError("Bitcoin has no prices, and the other coins are compared with it.")
    names, returns = aligned_returns(found)
    btc = returns[:, names.index("BTCUSD")]
    betas = {n: float(np.cov(returns[:, i], btc)[0, 1] / btc.var(ddof=1)) for i, n in enumerate(names) if n != "BTCUSD"}
    base = move(found["BTCUSD"], 30)
    better = sum(move(found[n], 30) > base for n in betas)
    wild = float(btc[-30:].std(ddof=1) * math.sqrt(365))
    return AgentOutput(
        f"Bitcoin moved {percent(base)} in 30 days, with a yearly volatility of {percent(wild, 0)}. "
        f"{better} of {counted(len(betas), 'other coin')} did better.",
        {
            "bitcoin_month": base,
            "beating_bitcoin": better / len(betas),
            "betas": betas,
            "yearly_volatility": wild,
        },
        stance=squash(base, 0.2),
        confidence=0.25,
    )


@A.agent(
    "commodity_market",
    "Commodity market",
    purpose="Watches gold, silver, and oil, and whether gold is unusually dear against silver.",
    method="Trend of each commodity and the gold-to-silver ratio measured in standard deviations of its last year",
    needs=(Need.GROUP,),
    outputs={
        "trend": "Distance of each commodity from its 50-day average",
        "gold_silver_ratio": "Ounces of silver for one ounce of gold, when both have prices",
        "ratio_deviations": "How far that ratio is from its yearly average, in standard deviations",
    },
    limits=("Funds such as GLD and USO stand in for the metals and oil themselves.",),
)
def commodity_market(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    found = ctx.group(["XAUUSD", "XAGUSD", "GLD", "USO"], minimum=1, minimum_bars=60)
    trend = {n: float(s.closes[-1] / s.closes[-50:].mean() - 1) for n, s in found.items()}
    ratio = deviations = None
    if {"XAUUSD", "XAGUSD"} <= set(found):
        gold, silver = found["XAUUSD"], found["XAGUSD"]
        common = sorted(set(gold.epochs.tolist()) & set(silver.epochs.tolist()))
        pick = lambda s: s.closes[np.isin(s.epochs, common)]  # noqa: E731
        history = pick(gold) / pick(silver)
        ratio = float(history[-1])
        deviations = float((ratio - history.mean()) / history.std(ddof=1))
    lead = max(trend, key=lambda n: abs(trend[n]))
    text = f"{lead} is {percent(abs(trend[lead]))} {'above' if trend[lead] > 0 else 'below'} its 50-day average."
    if ratio is not None and deviations is not None:
        text += f" Gold costs {ratio:.0f} times as much as silver, {abs(deviations):.1f} deviations from normal."
    return AgentOutput(text, {"trend": trend, "gold_silver_ratio": ratio, "ratio_deviations": deviations})


@A.agent(
    "index_market",
    "Index analysis",
    purpose="Reads the health of an index, the asked one or the home market's, and compares expected with actual "
    "volatility.",
    method="Distance from the yearly high, 200-day average, and the volatility index minus realized volatility",
    needs=_GROUP,
    outputs={
        "index": "The index that was read",
        "below_yearly_high": "How far the index is below its highest close of the past year",
        "above_200_day": "Distance from the 200-day average",
        "realised_volatility": "Actual yearly volatility over 21 days",
        "expected_volatility": "The volatility index, when it has prices",
        "volatility_premium": "Expected minus actual volatility; positive is normal",
    },
    limits=("The volatility index is available only for India here.",),
)
def index_market(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    symbol = "SPY" if ctx.has_instrument and ctx.instrument.category is MarketCategory.GLOBAL_EQUITIES else "NIFTY50"
    if ctx.has_instrument and ctx.instrument.category is MarketCategory.INDICES and ctx.instrument.symbol != "INDIAVIX":
        symbol = ctx.instrument.symbol  # a question about one index is not answered with another
    series = ctx.daily(260, symbol=symbol, minimum=200)
    below = float(1 - series.closes[-1] / series.closes[-252:].max())
    above = float(series.closes[-1] / series.closes[-200:].mean() - 1)
    actual = float(log_returns(series)[-21:].std(ddof=1) * math.sqrt(252))
    expected = premium = None
    if symbol == "NIFTY50":
        fear = ctx.group(["INDIAVIX"], minimum=0, minimum_bars=5).get("INDIAVIX")
        if fear is not None:
            expected = float(fear.closes[-1] / 100)
            premium = expected - actual
    return AgentOutput(
        f"{symbol} is {percent(below)} below its yearly high and {percent(abs(above))} "
        f"{'above' if above > 0 else 'below'} its 200-day average, with {percent(actual, 0)} yearly volatility.",
        {
            "index": symbol, "below_yearly_high": below, "above_200_day": above, "realised_volatility": actual,
            "expected_volatility": expected, "volatility_premium": premium,
        },
        stance=squash(above, 0.08),
        confidence=0.4,
    )  # fmt: skip


class YieldInputs(AgentParams):
    yields: dict[float, float] = Field(
        default_factory=dict,
        max_length=30,
        description="Yields by years to maturity, for example {2: 0.065, 10: 0.068}",
    )


@A.agent(
    "fixed_income",
    "Fixed income",
    purpose="Reads the shape of a yield curve you enter, or estimates the change in long yields from a bond fund.",
    method="Curve slope and curvature from your yields; otherwise fund price change divided by its duration",
    needs=(Need.BARS, Need.GROUP),
    params=YieldInputs,
    evidence=EvidenceLabel.PROXY_ESTIMATE,
    outputs={
        "curve": "Slope, curvature, and shape of the entered yields",
        "bond_fund_month": "Change of a long US bond fund over 21 days",
        "estimated_yield_change": "Yield change that would explain it",
    },
    limits=(
        "There is no free, official source for daily Indian bond yields here, so you enter them.",
        "The yield change assumes a duration of 16 years for the fund.",
    ),
)
def fixed_income(ctx: AgentContext, params: YieldInputs) -> AgentOutput:
    curve = derivatives.curve_shape(params.yields) if len(params.yields) >= 2 else None
    fund = change = None
    series = ctx.group(["TLT"], minimum=0, minimum_bars=25).get("TLT")
    if series is not None:
        fund = move(series, 21)
        change = -fund / 16.0
    if curve is None and fund is None:
        raise NeedsInput("Enter at least two bond yields, or connect a source with US bond funds.")
    parts = []
    if curve is not None:
        parts.append(f"The curve is {curve['shape']}, with {curve['slope'] * 100:.2f} points between short and long.")
    if fund is not None and change is not None:
        parts.append(f"Long US bonds moved {percent(fund)}, which fits a yield change of {change * 100:+.2f} points.")
    return AgentOutput(" ".join(parts), {"curve": curve, "bond_fund_month": fund, "estimated_yield_change": change})


class DerivativeInputs(AgentParams):
    future_price: float | None = Field(default=None, gt=0, description="Price of the future")
    days_to_expiry: float | None = Field(default=None, gt=0, le=1100, description="Days until it expires")
    option_strikes: dict[float, float] = Field(
        default_factory=dict, max_length=40, description="Price of the out-of-the-money option at each strike"
    )
    interest_rate: float = Field(default=0.065, ge=-0.05, le=0.5, description="Yearly interest rate")


@A.agent(
    "derivatives_market",
    "Derivatives market",
    purpose="Turns the futures and option prices you enter into what the market expects.",
    method="Implied carry of the future and implied volatility at each strike (Black-Scholes)",
    params=DerivativeInputs,
    minimum_bars=30,
    outputs={
        "spot": "Price of the underlying",
        "implied_carry": "Yearly return that is built into the future",
        "future_premium": "Future minus spot, as a share of spot",
        "implied_volatility": "Implied volatility at each strike",
        "skew": "Average volatility below the price minus above it",
        "against_realised": "Average implied minus actual volatility",
    },
    limits=("No free source for option chains is connected, so you enter the prices.", "Assumes European options."),
)
def derivatives_market(ctx: AgentContext, params: DerivativeInputs) -> AgentOutput:
    if params.days_to_expiry is None or (params.future_price is None and not params.option_strikes):
        raise NeedsInput("Enter the days to expiry and a futures price, or option prices by strike.")
    series = ctx.daily(260, minimum=30)
    spot, years = float(series.closes[-1]), params.days_to_expiry / 365.0
    carry = premium = skew = gap = None
    if params.future_price is not None:
        carry = derivatives.implied_carry(spot, params.future_price, years)
        premium = params.future_price / spot - 1
    surface = {}
    for strike, price in sorted(params.option_strikes.items()):
        surface[strike] = derivatives.implied_volatility(
            price, spot, strike, years, rate=params.interest_rate, is_call=strike >= spot
        )
    usable = {k: v for k, v in surface.items() if math.isfinite(v)}
    if usable:
        actual = volatility.close_to_close(series.tail(60)) * volatility.annualisation(series, ctx.instrument.calendar)
        gap = float(np.mean(list(usable.values()))) - actual
        below, above = [v for k, v in usable.items() if k < spot], [v for k, v in usable.items() if k >= spot]
        if below and above:
            skew = float(np.mean(below) - np.mean(above))
    parts = []
    if carry is not None and premium is not None:
        parts.append(f"The future is {percent(premium, 2)} away from spot, a yearly carry of {percent(carry)}.")
    if gap is not None:
        parts.append(f"Options expect {percent(abs(gap))} {'more' if gap > 0 else 'less'} volatility than there was.")
    return AgentOutput(
        " ".join(parts) or "None of the entered option prices is possible at this spot price.",
        {
            "spot": spot, "implied_carry": carry, "future_premium": premium, "implied_volatility": surface,
            "skew": skew, "against_realised": gap,
        },
    )  # fmt: skip


@A.agent(
    "energy_market",
    "Energy market",
    purpose="Detects oil shocks and measures how strongly this instrument reacts to oil.",
    method="Oil's weekly change in units of its usual weekly movement, and a regression on oil returns",
    needs=_GROUP,
    minimum_bars=60,
    outputs={
        "oil_week": "Oil's change over 5 days",
        "shock_size": "That change in usual weekly moves; beyond 2 is a shock",
        "is_shock": "Whether it counts as a shock",
        "sensitivity": "Usual change of this instrument when oil moves 1%",
        "p_value": "Chance of seeing such a sensitivity without a real link",
    },
    limits=("The oil fund USO loses value when contracts are rolled, so it is not the oil price itself.",),
)
def energy_market(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    symbol = ctx.instrument.symbol
    found = ctx.group([symbol, "USO"], minimum=2) if symbol != "USO" else ctx.group(["USO"], minimum=1)
    oil = found["USO"]
    week = move(oil, 5)
    usual = float(log_returns(oil)[:-5].std(ddof=1) * math.sqrt(5))
    size = math.log1p(week) / usual
    beta = p_value = None
    if symbol != "USO":
        names, returns = aligned_returns(found)
        fit = statistics.regress(returns[:, names.index(symbol)], returns[:, [names.index("USO")]], robust_lags=5)
        beta, p_value = fit.coefficients[1], fit.p_values[1]
    text = f"Oil moved {percent(week)} in 5 days, {abs(size):.1f} times its usual weekly move."
    if beta is not None and p_value is not None:
        real = "a real" if p_value < 0.05 else "no clear"
        text += f" There is {real} link with {symbol} ({beta:+.2f}% for each 1% in oil)."
    return AgentOutput(
        text,
        {"oil_week": week, "shock_size": size, "is_shock": abs(size) > 2, "sensitivity": beta, "p_value": p_value},
        stance=squash(beta * week, 0.03) if beta is not None and p_value is not None and p_value < 0.05 else None,
        confidence=0.2 if p_value is not None and p_value < 0.05 else None,
    )


class MacroInputs(AgentParams):
    base: CurrencyMacroSnapshot | None = Field(default=None, description="Figures for the first currency's economy")
    quote: CurrencyMacroSnapshot | None = Field(default=None, description="Figures for the second currency's economy")


@A.agent(
    "macro_economic_intelligence",
    "Macro-economic intelligence",
    purpose="Compares two economies for a currency pair: interest rates, prices, growth, and debt.",
    method="Weighs each difference between the official figures you enter; missing figures lower the coverage",
    params=MacroInputs,
    needs=(Need.BARS,),
    outputs={"comparison": "Each figure's part in the result, the overall score, and the coverage"},
    limits=("There is no free official feed for all figures, so you enter them with their dates.",),
)
def macro_economic_intelligence(ctx: AgentContext, params: MacroInputs) -> AgentOutput:
    if ctx.instrument.category is not MarketCategory.FOREIGN_EXCHANGE:
        raise NotApplicable("This compares two economies, so it needs a currency pair.")
    if params.base is None or params.quote is None:
        raise NeedsInput("Enter the official figures of both economies: policy rate, inflation, growth, and so on.")
    result = evaluate_fx_fundamentals(ctx.instrument, params.base, params.quote, today=ctx.now.date())
    score = float(result["fundamental_score"])
    for text in result["warnings"]:
        ctx.warn(text)
    first, second = result["base_currency"], result["quote_currency"]
    gap = result["real_rate_differential_bps"] / 100
    return AgentOutput(
        f"After inflation, interest in {first} is {abs(gap):.2f} points {'above' if gap > 0 else 'below'} {second}, "
        "and "
        f"growth differs by {result['growth_differential_pct']:+.1f} points.",
        {"comparison": result},
        stance=score,
        confidence=0.3 if not result["warnings"] else 0.15,
    )


@A.agent(
    "sector_analysis",
    "Sector analysis",
    purpose="Ranks the sectors of the share market and places this share within its own sector.",
    method="Average change of each sector's large shares over 21 and 63 days",
    needs=_GROUP,
    outputs={
        "sectors": "Each sector's average change and number of shares, best first",
        "own_sector": "This share's sector",
        "own_sector_rank": "Its place in the ranking",
        "against_sector": "This share's 63-day change minus its sector's",
    },
    limits=("Many sectors hold only one or two of the listed shares, so a sector can mean a single company.",),
)
def sector_analysis(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    item = ctx.instrument
    if not item.sector:
        raise NotApplicable("This instrument does not belong to a sector.")
    listed = [i for i in all_instruments() if i.category is item.category and i.sector and not i.symbol.endswith(".BO")]
    found = ctx.group([item.symbol, *(i.symbol for i in listed)], minimum=4, minimum_bars=65)
    groups: dict[str, list[str]] = {}
    for i in listed:
        if i.symbol in found:
            groups.setdefault(str(i.sector), []).append(i.symbol)
    rows = sorted(
        (
            {
                "sector": name,
                "shares": len(members),
                "month": float(np.mean([move(found[m], 21) for m in members])),
                "quarter": float(np.mean([move(found[m], 63) for m in members])),
            }
            for name, members in groups.items()
        ),
        key=lambda r: -float(str(r["quarter"])),
    )
    place = next((i + 1 for i, r in enumerate(rows) if r["sector"] == item.sector), None)
    others = [m for m in groups.get(item.sector, []) if m != item.symbol]
    against = move(found[item.symbol], 63) - float(np.mean([move(found[m], 63) for m in others])) if others else None
    text = f"{item.sector} is number {place} of {len(rows)} sectors over 63 days; {rows[0]['sector']} leads."
    if against is not None:
        text += f" {item.symbol} is {percent(abs(against))} {'ahead of' if against > 0 else 'behind'} its sector."
    return AgentOutput(
        text,
        {"sectors": rows, "own_sector": item.sector, "own_sector_rank": place, "against_sector": against},
        stance=squash(float(np.interp(place or 1, [1, max(2, len(rows))], [0.6, -0.6])), 1.0),
        confidence=0.25,
    )


@A.agent(
    "intermarket_relationships",
    "Intermarket relationships",
    purpose="Finds which other markets move with this one, and whether a link has recently changed.",
    method="Correlation of daily returns with shares, bonds, gold, oil, currencies, and bitcoin, with a test for each",
    needs=_GROUP,
    minimum_bars=80,
    outputs={
        "links": "Correlation with each market: whole period, last 30 days, and whether it is significant",
        "strongest": "Market with the strongest significant link",
        "changed": "Markets whose recent link differs by more than 0.4",
    },
    limits=("Markets close at different hours, which makes same-day links look weaker than they are.",),
)
def intermarket_relationships(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    symbol = ctx.instrument.symbol
    others = [s for s in _WORLD.values() if s != symbol and not same_asset(ctx.instrument, get_instrument(s))]
    found = ctx.group([symbol, *others], minimum=2, minimum_bars=80)
    if symbol not in found:
        raise InsufficientDataError(ctx.missing.get(symbol, "This instrument has no daily prices."))
    names = {s: n for n, s in _WORLD.items()}
    rows = []
    for other in (s for s in found if s != symbol):
        try:
            _, returns = aligned_returns({symbol: found[symbol], other: found[other]})
        except InsufficientDataError as exc:
            ctx.missing[other] = exc.message
            continue
        fit = statistics.correlation(returns[:, 0], returns[:, 1])
        rows.append(
            {
                "market": names[other],
                "symbol": other,
                "correlation": fit.pearson,
                "recent": fit.recent,
                "p_value": fit.p_value,
            }
        )
    if not rows:
        raise InsufficientDataError("No other market shares enough trading days with this one.")
    adjusted = statistics.adjust_p_values([float(r["p_value"]) for r in rows])  # type: ignore[arg-type]
    for row, p in zip(rows, adjusted, strict=True):
        row["significant"] = p < 0.05
    real = [r for r in rows if r["significant"]]
    strongest = max(real, key=lambda r: abs(float(r["correlation"])), default=None)  # type: ignore[arg-type]
    changed = [
        str(r["market"]) for r in rows
        if r["recent"] is not None and abs(float(r["recent"]) - float(r["correlation"])) > 0.4  # type: ignore[arg-type]
    ]  # fmt: skip
    text = (
        f"The strongest link is with {strongest['market']} ({number(float(strongest['correlation']))})."  # type: ignore[arg-type]
        if strongest
        else f"None of {len(rows)} other markets has a significant link with {symbol}."
    )
    return AgentOutput(
        text, {"links": rows, "strongest": strongest["market"] if strongest else None, "changed": changed}
    )


@A.agent(
    "news_and_events",
    "News and events",
    purpose="Weighs official releases, reports, and dates about this instrument and warns before a large one.",
    method="Word-list tone, turned to the instrument's side of a pair, weighted by impact and age",
    needs=(Need.NEWS,),
    outputs={
        "score": "Tone of the last week's news from -1 to 1, or none",
        "news": "News items that concern the instrument",
        "official": "How many of them an authority published itself",
        "doubtful": "How many repeat old news or contradict another report, and do not count",
        "headlines": "The newest headlines with their publishers, quoted as they are",
        "events": "Events from yesterday to two weeks ahead",
        "high_impact_soon": "Whether a high-impact item is within a day",
    },
    limits=(
        "It sees official releases, official dates, and what you entered. Company news needs your Upstox account or an "
        "Alpha Vantage key.",
        "A word list misses irony and context, and cannot tell what the price already reflects.",
    ),
    evidence=EvidenceLabel.HYPOTHESIS,
)
def news_and_events(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    found = ctx.news()
    news, events = found["news"], found["events"]
    if not news and not events:
        raise NoMarketDataError("No source in use has news or a date about this instrument.")
    if found["high_impact_soon"]:
        ctx.warn("A high-impact news item or event is within a day. Prices can jump past a stop.")
    score = found["score"]
    leaning = score is not None and abs(score) > 0.2
    tone = "no clear tone" if not leaning else "a good tone" if score > 0 else "a bad tone"
    official = sum(1 for n in news if n["classification"] in ("official", "official_view"))
    text = (
        f"{len(news)} news item(s) in the last week with {tone}, {official} of them official; "
        f"{len(events)} event(s) within two weeks."
    )
    return AgentOutput(
        text,
        {
            "score": score,
            "news": len(news),
            "official": official,
            "doubtful": sum(1 for n in news if n["doubt"]),
            # Foreign text. It was cleaned when it was read, and it is passed on as a quotation only.
            "headlines": [f'{n["source"]}: "{n["title"][:160]}"' for n in news[:5]],
            "events": [e["title"] for e in events],
            "high_impact_soon": found["high_impact_soon"],
        },  # fmt: skip
        stance=score * 0.6 if leaning else None,
        confidence=min(0.35, 0.1 + 0.05 * len(news)) if leaning else None,
    )
