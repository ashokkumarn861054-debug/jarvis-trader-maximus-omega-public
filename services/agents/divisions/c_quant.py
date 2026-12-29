"""Division C: statistics and probability."""

from __future__ import annotations

import math

import numpy as np
from pydantic import Field

from core.contracts.vocabulary import EvidenceLabel, Timeframe
from core.exceptions import InsufficientDataError
from services.agents.framework import AgentContext, AgentOutput, AgentParams, Division, Need
from services.agents.tools import aligned_returns, log_returns, number, percent, squash
from services.execution.costs import round_trip_cost_fraction
from services.quantitative import forecasting, montecarlo, regimes, statistics

C = Division("C")
_GROUP = (Need.BARS, Need.GROUP)


@C.agent(
    "statistical_analysis",
    "Statistical analysis",
    purpose="Describes how returns are distributed and whether past returns say anything about the next one.",
    method="Moments, a normality test, and a joint test of the first ten autocorrelations that allows for calm and "
    "wild times",
    minimum_bars=100,
    outputs={
        "distribution": "Average, spread, skew, tails, and extremes of returns",
        "memory_p_value": "Chance of seeing such autocorrelation in independent returns",
        "has_memory": "Whether returns depend on earlier ones",
        "size_has_memory": "Whether the size of moves depends on earlier sizes",
    },
    limits=("Describes the past sample. Markets change their behaviour.",),
)
def statistical_analysis(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    r = log_returns(ctx.bars())
    facts = statistics.describe(r)
    _, p_value = statistics.ljung_box(r, clustered=True)
    _, size_p = statistics.ljung_box(np.abs(r))
    tails = "fatter than" if facts["excess_kurtosis"] > 0.5 else "about as fat as"
    return AgentOutput(
        f"The usual bar moves {percent(facts['std'], 2)}, with tails {tails} in a normal distribution. "
        + (
            "The next return depends a little on earlier ones, which costs can easily eat."
            if p_value < 0.05
            else "Past returns say nothing about the next one."
        ),
        {
            "distribution": facts, "memory_p_value": p_value, "has_memory": p_value < 0.05,
            "size_has_memory": size_p < 0.05,
        },
    )  # fmt: skip


class FirstTouchParams(AgentParams):
    target: float | None = Field(
        default=None, gt=0, le=1, description="Rise that counts as success, as a fraction; empty for a usual move"
    )
    stop: float | None = Field(
        default=None, gt=0, lt=1, description="Fall that counts as failure, as a fraction; empty for half the target"
    )
    bars_ahead: int = Field(default=20, ge=1, le=250, description="How many bars to wait")


#: Prices are compared once a bar, so a level is passed later and by more than in a market that is always watched.
#: Moving both levels this many deviations closer corrects it (Broadie, Glasserman, and Kou 1997).
_WATCHED_ONCE = 0.5826


@C.agent(
    "probability_modeling",
    "Probability of target before stop",
    purpose="Estimates how likely the price is to rise by one amount before it falls by another.",
    method="Replays past moves, sized for today's swings and without their trend, 4,000 times and counts which side "
    "comes first",
    params=FirstTouchParams,
    minimum_bars=150,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "target": "Rise that counts as success",
        "stop": "Fall that counts as failure",
        "target_first": "Probability that the target is reached first",
        "stop_first": "Probability that the stop is reached first",
        "neither": "Probability that neither is reached in time",
        "break_even": "Share of decided trades that must reach the target to break even after costs",
        "expected_value": "Average result per trade after costs, as a fraction; below zero, as in any fair game",
    },
    limits=(
        "Assumes no trend, so it shows the shape of the odds and not a forecast.",
        "A stop can fill at a worse price.",
    ),
)
def probability_modeling(ctx: AgentContext, params: FirstTouchParams) -> AgentOutput:
    s = ctx.bars()
    r = log_returns(s)
    growth = np.log(montecarlo.simulate_paths(r, params.bars_ahead, paths=4_000, drift=0.0))
    usual = float(np.sqrt(np.mean(np.diff(growth, axis=1, prepend=0.0) ** 2)))
    target = params.target or float(f"{min(0.9, math.expm1(usual * math.sqrt(params.bars_ahead))):.0e}")
    stop = params.stop or min(0.5, target / 2)
    rise, fall = math.log1p(target), -math.log1p(-stop)
    up = growth >= max(rise / 4, rise - _WATCHED_ONCE * usual)
    down = growth <= -max(fall / 4, fall - _WATCHED_ONCE * usual)
    never = growth.shape[1]
    first_up = np.where(up.any(axis=1), up.argmax(axis=1), never)
    first_down = np.where(down.any(axis=1), down.argmax(axis=1), never)
    won, lost = float(np.mean(first_up < first_down)), float(np.mean(first_down < first_up))
    ended = np.expm1(growth[(first_up == never) & (first_down == never), -1])
    price = float(s.closes[-1])
    size = max(ctx.instrument.min_quantity, 10_000 / (price * ctx.instrument.contract_size))
    cost = round_trip_cost_fraction(ctx.instrument, price, size)
    value = won * target - lost * stop + float(ended.sum()) / len(growth) - cost
    even = min(1.0, (stop + cost) / (stop + target))
    return AgentOutput(
        f"In {params.bars_ahead} bars without a trend, a rise of {percent(target)} comes first in {percent(won, 0)} of "
        f"replays and a fall of {percent(stop)} in {percent(lost, 0)}. That is a fair game, minus costs. It pays only "
        f"when the target wins more than {percent(even, 0)} of decided trades, so you need a reason to expect that.",
        {
            "target": target, "stop": stop, "target_first": won, "stop_first": lost, "neither": 1 - won - lost,
            "break_even": even, "expected_value": value,
        },
    )  # fmt: skip


@C.agent(
    "bayesian_inference",
    "Bayesian updating",
    purpose="Updates a cautious starting belief about rising bars and average return with the evidence.",
    method="Beta belief for the share of rising bars and a normal belief for the average return, starting at no edge",
    minimum_bars=60,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "rising_share": "Believed share of rising bars with its 95% range",
        "chance_above_half": "Probability that rising bars are really more common than falling ones",
        "chance_positive_average": "Probability that the true average return is positive",
        "believed_average": "Believed average return per bar",
    },
    limits=("The starting belief is that there is no edge, so short histories barely move it.",),
)
def bayesian_inference(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    r = log_returns(ctx.bars())
    moved = r[r != 0]
    belief = statistics.BetaBelief(50.0, 50.0).update(int((moved > 0).sum()), int((moved < 0).sum()))
    # Before looking, a yearly return beyond the size of the yearly volatility would be surprising: few markets kept
    # that up for long. A wider belief would read a direction into any stretch of luck.
    year = ctx.instrument.calendar.periods_per_year(ctx.timeframe)
    prior = statistics.NormalBelief(0.0, (0.5 * float(r.std(ddof=1))) ** 2 / year)
    average = prior.update(r, float(r.var(ddof=1)))
    above, positive = belief.probability_above(0.5), average.probability_positive()
    low, high = belief.interval()
    return AgentOutput(
        f"Rising bars are believed to make up {percent(belief.mean)} (between {percent(low)} and {percent(high)}). The "
        f"average return is positive with probability {percent(positive, 0)}.",
        {
            "rising_share": {"mean": belief.mean, "low": low, "high": high}, "chance_above_half": above,
            "chance_positive_average": positive, "believed_average": average.mean,
        },
        stance=2 * positive - 1,
        confidence=min(0.4, abs(2 * positive - 1)),
    )  # fmt: skip


@C.agent(
    "hypothesis_testing",
    "Calendar effects",
    purpose="Tests popular claims, such as 'Mondays are weak', and keeps only the ones that survive the test.",
    method="Difference in average return for each weekday and the turn of the month, corrected for testing several",
    minimum_bars=250,
    outputs={
        "average_return": "Test of whether the average daily return differs from zero",
        "effects": "Each tested claim with its size and corrected p-value",
        "survivors": "Claims that remain after the correction",
    },
    limits=("Calendar effects that others know about tend to disappear.",),
)
def hypothesis_testing(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.daily(2000)
    r = log_returns(s)
    days = [c.timestamp for c in s.candles[1:]]
    months = [d.month for d in days]
    groups = {
        name: np.array([d.weekday() == i for d in days])
        for i, name in enumerate(("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"))
    }
    # The last trading day of a month is known only once the next month has begun.
    last_day = np.array([i + 1 < len(months) and months[i] != months[i + 1] for i in range(len(months))])
    first_day = np.concatenate([[False], last_day[:-1]])
    groups["turn of the month"] = last_day | first_day
    rows = []
    for name, chosen in groups.items():
        if chosen.sum() < 20:
            continue
        fit = statistics.regress(r, chosen.astype(float)[:, None], robust_lags=5)
        rows.append(
            {"claim": name, "difference": fit.coefficients[1], "p_value": fit.p_values[1], "days": int(chosen.sum())}
        )
    for row, p in zip(rows, statistics.adjust_p_values([float(str(x["p_value"])) for x in rows]), strict=True):
        row["corrected_p_value"] = p
    survivors = [str(x["claim"]) for x in rows if float(str(x["corrected_p_value"])) < 0.05]
    return AgentOutput(
        f"Of {len(rows)} calendar claims, {len(survivors)} {'survives' if len(survivors) == 1 else 'survive'} the test"
        + (f": {', '.join(survivors)}." if survivors else ". What looks like a pattern is most likely chance."),
        {"average_return": statistics.mean_test(r), "effects": rows, "survivors": survivors},
    )


@C.agent(
    "correlation",
    "Correlation with peers",
    purpose="Shows which similar instruments move together with this one, and which could spread risk.",
    method="Correlation of daily returns with every listed peer over a year and over the last 30 days",
    needs=_GROUP,
    minimum_bars=80,
    outputs={
        "peers": "Correlation with each peer, highest first",
        "average": "Average correlation",
        "best_spread": "Peer with the lowest correlation",
        "rising": "Whether correlations rose in the last 30 days, which weakens spreading risk",
    },
    limits=("Correlation rises in market falls, just when spreading risk is needed.",),
)
def correlation(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    symbol = ctx.instrument.symbol
    found = ctx.group([symbol, *ctx.peers(12)], minimum=2, minimum_bars=80)
    names, table = aligned_returns(found)
    own = table[:, names.index(symbol)]
    rows = []
    for i, name in enumerate(names):
        if name != symbol:
            fit = statistics.correlation(own, table[:, i])
            rows.append({"symbol": name, "correlation": fit.pearson, "recent": fit.recent})
    rows.sort(key=lambda x: -float(str(x["correlation"])))
    average = float(np.mean([float(str(x["correlation"])) for x in rows]))
    recent = [float(str(x["recent"])) for x in rows if x["recent"] is not None]
    rising = bool(recent and np.mean(recent) > average + 0.1)
    return AgentOutput(
        f"{symbol} moves most like {rows[0]['symbol']} ({number(float(str(rows[0]['correlation'])))}) and least like "
        f"{rows[-1]['symbol']} ({number(float(str(rows[-1]['correlation'])))}). The average is {number(average)}.",
        {"peers": rows, "average": average, "best_spread": rows[-1]["symbol"], "rising": rising},
    )


@C.agent(
    "cointegration",
    "Cointegration",
    purpose="Looks for a peer whose price stays in a stable long-run relation with this one.",
    method="Engle-Granger test against each peer; the more peers are tried, the stricter the limit",
    needs=_GROUP,
    minimum_bars=250,
    outputs={
        "tests": "Test result against each peer, strongest first, with the hedge ratio overall and over 120 bars",
        "partner": "Peer that passes, if any",
        "limit": "Significance level that was required",
    },
    limits=("A past relation can end for good, for example after a merger.",),
)
def cointegration(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    symbol = ctx.instrument.symbol
    found = ctx.group([symbol, *ctx.peers(12)], count=500, minimum=2, minimum_bars=250)
    base = found[symbol]
    rows = []
    for name, other in found.items():
        if name == symbol:
            continue
        ctx.check()
        shared = sorted(set(base.epochs.tolist()) & set(other.epochs.tolist()))
        if len(shared) < 250:
            continue
        y, x = (np.log(z.closes[np.isin(z.epochs, shared)]) for z in (base, other))
        fit = statistics.engle_granger(y, x)
        # The ratio over the last 120 shared bars, to show whether it has moved since the start.
        recent = statistics.regress(y[-120:], x[-120:].reshape(-1, 1))
        rows.append(
            {
                "symbol": name, "statistic": fit.test.statistic, "hedge_ratio": fit.hedge_ratio,
                "hedge_ratio_recent": float(recent.coefficients[-1]),
                "half_life_bars": fit.half_life, "spread_deviations": fit.zscore,
                "passes_5pct": fit.test.statistic < fit.test.critical_5,
                "passes_1pct": fit.test.statistic < fit.test.critical_1,
            }
        )  # fmt: skip
    if not rows:
        raise InsufficientDataError("No peer shares 250 trading days with this instrument.")
    rows.sort(key=lambda z: float(str(z["statistic"])))
    strict = len(rows) >= 4
    partner = rows[0] if rows[0]["passes_1pct" if strict else "passes_5pct"] else None
    text = f"None of {len(rows)} peers has a stable long-run relation with {symbol}."
    if partner:
        text = f"{symbol} stays in a stable relation with {partner['symbol']}."
        whole, current = float(str(partner["hedge_ratio"])), float(str(partner["hedge_ratio_recent"]))
        if abs(current - whole) > 0.25 * abs(whole):
            text += f" The ratio between them has drifted from {whole:.3g} to {current:.3g}."
    return AgentOutput(text, {"tests": rows, "partner": partner, "limit": 0.01 if strict else 0.05})


@C.agent(
    "regression",
    "Market regression",
    purpose="Splits this instrument's returns into the market's part and its own.",
    method="Regression of daily returns on the market index with errors that allow for changing volatility",
    needs=_GROUP,
    minimum_bars=100,
    outputs={
        "benchmark": "Index used as the market",
        "beta": "Usual change when the market moves 1%",
        "beta_range": "95% range of beta",
        "yearly_alpha": "Yearly return that the market does not explain",
        "alpha_p_value": "Chance of seeing such an alpha by luck",
        "explained": "Share of movement that comes from the market",
    },
    limits=("Beta is an average of the period and changes with time.",),
)
def regression(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    symbol, market = ctx.instrument.symbol, ctx.benchmark
    found = ctx.group([symbol, market], count=500, minimum=2, minimum_bars=100)
    names, table = aligned_returns(found, 100)
    fit = statistics.regress(table[:, names.index(symbol)], table[:, [names.index(market)]], robust_lags=5)
    beta, error = fit.coefficients[1], fit.standard_errors[1]
    alpha = fit.coefficients[0] * ctx.instrument.calendar.periods_per_year(Timeframe.D1)
    real = fit.p_values[0] < 0.05
    extra = "It beat or lagged the market by more than chance." if real else "There is no proven extra return."
    return AgentOutput(
        f"{symbol} moves {beta:.2f}% for each 1% in {market}, which explains {percent(fit.r_squared, 0)} of its "
        "movement. "
        f"{extra}",
        {
            "benchmark": market, "beta": beta, "beta_range": [beta - 1.96 * error, beta + 1.96 * error],
            "yearly_alpha": alpha, "alpha_p_value": fit.p_values[0], "explained": fit.r_squared,
        },
        stance=squash(alpha, 0.3) if real else 0.0,
        confidence=0.3 if real else 0.05,
    )  # fmt: skip


class HorizonParams(AgentParams):
    bars_ahead: int = Field(default=5, ge=1, le=60, description="How many bars ahead")


@C.agent(
    "time_series",
    "Time-series forecast",
    purpose="Gives a price range for the next bars, and a direction only when a model has earned it.",
    method="Compares drift, autoregressive, smoothing, and Kalman-filter trend models with 'no change' on unseen bars",
    params=HorizonParams,
    minimum_bars=250,
    evidence=EvidenceLabel.FORECAST,
    timeout=30,
    outputs={
        "forecast": "Chosen model, 80% and 90% ranges, chance of a rise, and each model's test",
        "has_edge": "Whether any model beat 'no change'",
    },
    limits=("Most of the time no model beats 'no change'. Then only the range is meaningful.",),
)
def time_series(ctx: AgentContext, params: HorizonParams) -> AgentOutput:
    s = ctx.bars()
    found = forecasting.best_forecast(log_returns(s), float(s.closes[-1]), params.bars_ahead)
    low, high = found["range_80"]
    chance = float(found["probability_up"])
    text = f"In {params.bars_ahead} bars the price is likely (80%) between {ctx.price(low)} and {ctx.price(high)}."
    text += (
        f" The {str(found['model']).replace('_', ' ')} model gives a rise a {percent(chance, 0)} chance."
        if found["has_edge"]
        else " No model could tell the direction better than chance."
    )
    return AgentOutput(
        text,
        {"forecast": found, "has_edge": found["has_edge"]},
        stance=2 * chance - 1 if found["has_edge"] else 0.0,
        confidence=0.4 if found["has_edge"] else 0.05,
    )


@C.agent(
    "mean_reversion_research",
    "Mean reversion research",
    purpose="Tests whether the price tends to return to an average, which some strategies need.",
    method="Unit-root test, Hurst exponent, and a test of the variance of 10-bar moves against 1-bar moves",
    minimum_bars=250,
    outputs={
        "returns_to_average": "Verdict of the tests together: yes, trends instead, or no clear answer",
        "unit_root_test": "Test of whether the price wanders freely",
        "hurst": "Below 0.5 returns to an average, above 0.5 trends",
        "variance_ratio": "Below 1 returns to an average, above 1 trends",
        "variance_ratio_z": "Distance of that ratio from 1 in standard errors; beyond 2 is unlikely to be chance",
        "half_life_bars": "Bars until half of a deviation is gone",
    },
    limits=("Share prices almost never pass the strict test. Spreads between two shares sometimes do.",),
)
def mean_reversion_research(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    prices = np.log(ctx.bars().closes)
    root, hurst = statistics.adf_test(prices), statistics.hurst_exponent(prices)
    ratio, distance = statistics.variance_ratio_test(prices, 10)
    pulled = root.stationary or (distance < -1.96 and hurst < 0.5)
    verdict = "yes" if pulled else "trends instead" if distance > 1.96 and hurst > 0.5 else "no clear answer"
    return AgentOutput(
        {
            "yes": "The price tends to return to its average",
            "trends instead": "The price tends to keep going, so buying dips blindly fits it badly",
            "no clear answer": "The price behaves much like a random walk, with no clear pull to an average",
        }[verdict]
        + f" (Hurst exponent {hurst:.2f}, variance ratio {ratio:.2f}).",
        {
            "returns_to_average": verdict, "unit_root_test": root, "hurst": hurst, "variance_ratio": ratio,
            "variance_ratio_z": distance, "half_life_bars": statistics.half_life(prices) if root.stationary else None,
        },
    )  # fmt: skip


@C.agent(
    "statistical_arbitrage",
    "Statistical arbitrage",
    purpose="Asks whether this share is cheap or dear against what its peers' common moves imply.",
    method="Removes the main common factors of the peer group, measures the leftover's distance from its average, and "
    "compares its pull back with that of shuffled copies",
    needs=_GROUP,
    minimum_bars=130,
    outputs={
        "score": "Leftover in standard deviations; beyond 2 is unusual",
        "half_life_bars": "Days until half of the gap usually closes",
        "chance": "How often luck alone gives such a pull back to the average",
        "tradeable": "Whether the leftover returns to its average, more than by luck and fast enough to use",
        "factors": "How many common factors were removed",
        "explained": "Share of the movement that the common factors explain",
    },
    limits=("Needs selling short, which delivery trading in Indian shares does not allow.",),
)
def statistical_arbitrage(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    symbol = ctx.instrument.symbol
    found = ctx.group([symbol, *ctx.peers(20)], minimum=6, minimum_bars=130)
    names, table = aligned_returns(found, 120)
    own = names.index(symbol)
    others = [i for i in range(len(names)) if i != own]
    parts = statistics.principal_components(table[:, others], [names[i] for i in others], count=3)
    count = max(1, min(3, int(parts["meaningful_factors"])))
    window = min(120, len(table))
    fit = statistics.regress(table[-window:, own], np.asarray(parts["scores"])[-window:, :count])
    gap = np.cumsum(fit.residuals)
    half = statistics.half_life(gap)
    score = float((gap[-1] - gap.mean()) / gap.std(ddof=1)) if gap.std() > 0 else 0.0
    chance = statistics.reversion_p_value(fit.residuals)
    usable = half is not None and half < window / 4 and chance < 0.05
    speed = (
        f"and such gaps halve in about {half:.0f} days"
        if usable and half
        else "but its past gaps closed no more often than by luck"
    )
    return AgentOutput(
        f"{symbol} is {abs(score):.1f} deviations {'above' if score > 0 else 'below'} what its peers imply, {speed}.",
        {
            "score": score, "half_life_bars": half, "chance": chance, "tradeable": usable, "factors": count,
            "explained": fit.r_squared,
        },
        stance=-squash(score, 2.0) if usable and abs(score) > 1 else 0.0,
        confidence=0.3 if usable and abs(score) > 1.5 else 0.05,
    )  # fmt: skip


@C.agent(
    "pairs_trading_research",
    "Pair search",
    purpose="Searches the peer group for two shares whose prices stay close, and checks that this lasted.",
    method="Smallest distance between scaled prices in the first half; in the second half the gap must keep closing, "
    "by a unit-root test at the 1% level because five pairs are tried",
    needs=_GROUP,
    minimum_bars=250,
    outputs={
        "pairs": "Closest pairs with their distance in both halves",
        "stable": "Pairs whose gap also kept closing later",
        "tested": "How many pairs were compared",
    },
    limits=("Only finds candidates. The pair back-test shows whether trading them would have paid.",),
)
def pairs_trading_research(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    found = ctx.group([ctx.instrument.symbol, *ctx.peers(14)], count=500, minimum=3, minimum_bars=250)
    names, table = aligned_returns(found, 240)
    prices = np.vstack([np.zeros(len(names)), np.cumsum(table, axis=0)])
    half = len(prices) // 2
    rows = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            spread = prices[:, i] - prices[:, j]
            early, late = spread[:half], spread[half:]
            rows.append((float(early.std(ddof=1)), float(late.std(ddof=1)), names[i], names[j], late))
    rows.sort(key=lambda x: x[0])
    best, stable = [], []
    for before, after, first, second, late in rows[:5]:
        # Two prices that share only the market also stay near each other for a while. A pair needs a gap that closes.
        test = statistics.adf_test(late)
        closes = test.statistic < test.critical_1
        best.append(
            {
                "first": first, "second": second, "distance_before": before, "distance_after": after,
                "gap_closes": closes,
            }
        )  # fmt: skip
        if closes:
            stable.append(f"{first} and {second}")
    return AgentOutput(
        f"Of {len(rows)} pairs, the {len(best)} closest were checked again on later data. "
        + (f"The gap kept closing for {'; '.join(stable)}." if stable else "In none of them did the gap keep closing."),
        {"pairs": best, "stable": stable, "tested": len(rows)},
    )


@C.agent(
    "factor_modeling",
    "Factor model",
    purpose="Explains returns by market, momentum, and low-volatility factors built from the peer group.",
    method="Builds each factor from the group's own shares and regresses this instrument on all of them",
    needs=_GROUP,
    minimum_bars=200,
    outputs={
        "loadings": "Sensitivity to each factor with its p-value",
        "explained": "Share of movement that the factors explain",
        "unexplained_yearly_return": "Yearly return that is left",
        "group_size": "Number of shares used to build the factors",
    },
    limits=("The factors come from a small group of large shares and only resemble the academic ones.",),
)
def factor_modeling(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    symbol = ctx.instrument.symbol
    found = ctx.group([symbol, *ctx.peers(24)], count=400, minimum=8, minimum_bars=200)
    names, table = aligned_returns(found, 190)
    own = table[:, names.index(symbol)]
    group = np.delete(table, names.index(symbol), axis=1)
    lookback, start = 63, 63
    third = max(2, group.shape[1] // 3)
    momentum, calm = [], []
    for t in range(start, len(group)):
        past = group[t - lookback : t]  # yesterday and earlier only
        strong = np.argsort(past.sum(axis=0))
        quiet = np.argsort(past.std(axis=0))
        momentum.append(group[t, strong[-third:]].mean() - group[t, strong[:third]].mean())
        calm.append(group[t, quiet[:third]].mean() - group[t, quiet[-third:]].mean())
    factors = np.column_stack([group[start:].mean(axis=1), momentum, calm])
    fit = statistics.regress(own[start:], factors, robust_lags=5)
    labels = ("market", "momentum", "low_volatility")
    loadings = {n: {"loading": fit.coefficients[i + 1], "p_value": fit.p_values[i + 1]} for i, n in enumerate(labels)}
    real = [n.replace("_", " ") for n in labels if loadings[n]["p_value"] < 0.05]
    return AgentOutput(
        f"The factors explain {percent(fit.r_squared, 0)} of the movement. "
        + (f"Clear links: {', '.join(real)}." if real else "None of the links is clear."),
        {
            "loadings": loadings, "explained": fit.r_squared,
            "unexplained_yearly_return": fit.coefficients[0] * ctx.instrument.calendar.periods_per_year(Timeframe.D1),
            "group_size": group.shape[1],
        },
    )  # fmt: skip


class RangeParams(AgentParams):
    bars_ahead: int = Field(default=5, ge=1, le=260, description="How many bars ahead")


@C.agent(
    "monte_carlo",
    "Monte Carlo simulation",
    purpose="Shows the spread of possible prices, the worst dips on the way, and how often such a range held before.",
    method="4,000 paths of past moves sized for today's swings (filtered historical simulation), compared with moves "
    "replayed as they were and with a bell curve; all without drift",
    params=RangeParams,
    minimum_bars=150,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "last_price": "The last close, which the ranges start from",
        "range_90": "Prices between which 9 of 10 cases end",
        "track_record": "How many earlier periods stayed inside such a range",
        "today": "Percentiles, chance of loss, and dips for a market that swings as it does now",
        "replayed": "The same from past returns as they were",
        "bell_curve": "The same from a normal distribution",
        "difference": "How much worse the replayed bad case is than the bell curve's",
    },
    limits=("Assumes that the future is made of moves like the past ones. New kinds of shocks are not in it.",),
)
def monte_carlo(ctx: AgentContext, params: RangeParams) -> AgentOutput:
    s = ctx.bars(2_000)
    moves, now = log_returns(s), float(s.closes[-1])
    r, views = moves[-1_000:], {}
    for name, method in (("today", "filtered_bootstrap"), ("replayed", "block_bootstrap"), ("bell_curve", "normal")):
        view = montecarlo.simulate_summary(r, params.bars_ahead, paths=4_000, method=method).as_dict()
        view.pop("fan", None)
        views[name] = view
        ctx.check()
    record = montecarlo.range_record(moves, params.bars_ahead)
    today = views["today"]
    past = {
        "held": " On its own past this range held as often as it should.",
        "too_wide": " On its own past this range held more often than it promises.",
        "too_narrow": f" On its own past this range held in only {percent(record['share'] or 0.0, 0)} of the periods.",
    }.get(str(record["verdict"]), "")
    return AgentOutput(
        f"In one of twenty cases the price is at least {percent(abs(today['percentiles']['5']))} lower after "
        f"{params.bars_ahead} bars; dips on the way exceed {percent(today['worst_drawdown_95'])} in one of twenty."
        + past,
        {
            "last_price": now,
            "range_90": [now * (1 + today["percentiles"][k]) for k in ("5", "95")],
            "track_record": record,
            **views,
            "difference": views["replayed"]["percentiles"]["5"] - views["bell_curve"]["percentiles"]["5"],
        },
        warnings=["The range was too narrow in the past, so expect larger moves than it shows."]
        if record["verdict"] == "too_narrow"
        else [],
    )


class ScenarioParams(AgentParams):
    market_move: float = Field(default=-0.1, ge=-0.9, le=1.0, description="Move of the market index as a fraction")


@C.agent(
    "scenario_modeling",
    "What-if scenarios",
    purpose="Answers 'what would this do if the market fell 10%?' with an honest range.",
    method="Regression on the market index, separately for falling days, with the leftover movement as uncertainty",
    needs=_GROUP,
    params=ScenarioParams,
    minimum_bars=120,
    evidence=EvidenceLabel.HYPOTHESIS,
    outputs={
        "scenario": "The assumed move of the market",
        "expected": "Expected move of this instrument",
        "range_90": "90% range around it",
        "beta_all": "Sensitivity over all days",
        "beta_falling": "Sensitivity on days when the market fell",
        "price": "Price that the expected move leads to",
    },
    limits=("Links between markets often change in a crash, so the real range is wider.",),
)
def scenario_modeling(ctx: AgentContext, params: ScenarioParams) -> AgentOutput:
    symbol, market = ctx.instrument.symbol, ctx.benchmark
    found = ctx.group([symbol, market], count=750, minimum=2, minimum_bars=120)
    names, table = aligned_returns(found, 100)
    y, x = table[:, names.index(symbol)], table[:, names.index(market)]
    fit = statistics.regress(y, x[:, None])
    fall = x < 0
    down = statistics.regress(y[fall], x[fall][:, None]) if fall.sum() >= 40 else fit
    beta = down.coefficients[1] if params.market_move < 0 else fit.coefficients[1]
    centre = beta * math.log1p(params.market_move)
    # The shock is spread over about ten days, each with its own unexplained movement.
    spread = math.sqrt(10 * fit.residual_std**2 + (fit.standard_errors[1] * math.log1p(params.market_move)) ** 2)
    low, high = math.expm1(centre - 1.645 * spread), math.expm1(centre + 1.645 * spread)
    expected = math.expm1(centre)
    return AgentOutput(
        f"If {market} moved {percent(params.market_move, 0)}, {symbol} would move about {percent(expected)}, most "
        "likely "
        f"between {percent(low)} and {percent(high)}.",
        {
            "scenario": {"market": market, "move": params.market_move}, "expected": expected, "range_90": [low, high],
            "beta_all": fit.coefficients[1], "beta_falling": down.coefficients[1],
            "price": float(found[symbol].closes[-1]) * (1 + expected),
        },
    )  # fmt: skip


@C.agent(
    "regime_detection",
    "Regime detection",
    purpose="Names the present market condition, so that a strategy is used only where it was shown to work.",
    method="Fixed rules for trend, range, and volatility; a hidden Markov model and a change test as second opinions",
    minimum_bars=200,
    timeout=30,
    outputs={
        "regime": "Main condition, everything that applies, and the measurements behind it",
        "hidden_state": "Calm or wild state of the hidden Markov model with its probability and usual length",
        "recent_change": "Whether the behaviour changed lately",
        "agree": "Whether rules and model agree about volatility",
    },
    limits=("The limits between conditions are conventions, not laws.",),
)
def regime_detection(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    reading = regimes.classify_regime(s)
    model = regimes.choose_hmm(log_returns(s))
    ctx.check()
    chances = model.filtered(log_returns(s))[-1]
    state = int(np.argmax(chances))
    order = np.argsort(model.deviations)
    calmness = ("calm" if state == order[0] else "wild") if model.states > 1 else "single"
    lasting = model.expected_duration()[state] if model.states > 1 else None
    change = regimes.cusum_change(s)
    wild = regimes.Regime.HIGH_VOLATILITY in reading.active
    agree = calmness == "single" or wild == (calmness == "wild")
    name, reasons = reading.primary.value.replace("_", " "), " ".join(reading.reasons[:2])
    text = reasons if reading.primary is regimes.Regime.UNCLASSIFIED else f"Market condition: {name}. {reasons}".strip()
    if model.states > 1:
        text += f" The size of the newest moves fits its {calmness} times ({percent(float(chances[state]), 0)} sure)."
        if not agree:
            text += " The two readings disagree, which is common when conditions are changing."
    return AgentOutput(
        text,
        {
            "regime": reading,
            "hidden_state": {"state": calmness, "probability": float(chances[state]), "usual_length_bars": lasting},
            "recent_change": change,
            "agree": agree,
        },
        stance=0.4 * reading.direction if reading.primary is regimes.Regime.TRENDING else 0.0,
        confidence=0.3 if reading.primary is regimes.Regime.TRENDING else 0.1,
    )


@C.agent(
    "forecast_evaluation",
    "Forecast evaluation",
    purpose="Checks the forecasts this application made before against what really happened.",
    method="Brier score against always saying 50%, calibration, and how often the price stayed in the range",
    needs=(Need.FORECASTS,),
    outputs={
        "scored": "Forecasts whose outcome is known",
        "waiting": "Forecasts still open",
        "brier": "Average squared error of the probabilities; 0.25 is what a coin gets",
        "skill": "Improvement over a coin; negative is worse",
        "inside_range": "Share of outcomes inside the 80% range",
        "by_model": "The same figures for each model",
    },
    limits=("Below about 100 scored forecasts, good and bad luck still dominate.",),
)
def forecast_evaluation(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    rows = ctx.forecasts()
    done = [f for f in rows if f["outcome_price"] is not None and f["data_class"] != "simulated"]
    if not done:
        raise InsufficientDataError(f"No forecast has been scored yet; {len(rows)} are waiting for their date.")

    def grade(items: list[dict[str, object]]) -> dict[str, float | int]:
        p = np.array([float(str(f["probability_up"])) for f in items])
        start, end = (np.array([float(str(f[k])) for f in items]) for k in ("reference_price", "outcome_price"))
        inside = [
            float(str(f["interval_low"])) <= e <= float(str(f["interval_high"]))
            for f, e in zip(items, end, strict=True)
        ]
        brier = float(np.mean((p - (end > start)) ** 2))
        return {"count": len(items), "brier": brier, "skill": 1 - brier / 0.25, "inside_range": float(np.mean(inside))}

    total = grade(done)
    models = {str(f["model"]) for f in done}
    return AgentOutput(
        f"{len(done)} forecasts were scored. They are {'better' if total['skill'] > 0 else 'no better'} than a coin, "
        "and "
        f"{percent(float(total['inside_range']), 0)} of prices stayed inside the 80% range.",
        {
            "scored": len(done), "waiting": len(rows) - len(done), "brier": total["brier"], "skill": total["skill"],
            "inside_range": total["inside_range"],
            "by_model": {m: grade([f for f in done if f["model"] == m]) for m in sorted(models)},
        },
        warnings=["Fewer than 100 forecasts were scored, so this can still be luck."] if len(done) < 100 else [],
    )  # fmt: skip
