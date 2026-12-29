"""Division F: strategy research. Every claim comes from a back-test with costs on bars that were kept aside."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from pydantic import Field

from core.contracts.market import FloatArray
from core.contracts.vocabulary import EvidenceLabel, Timeframe
from core.exceptions import InsufficientDataError, InvalidRequestError, JarvisError
from services.agents.framework import AgentContext, AgentOutput, AgentParams, Division, Need, NeedsInput, NotApplicable
from services.agents.tools import aligned_returns, counted, has_range, log_returns, number, percent
from services.execution.costs import round_trip_cost_fraction
from services.markets.instruments import get_instrument
from services.quantitative import derivatives, montecarlo, statistics, volatility
from services.quantitative.indicators import donchian
from services.research.lab import evaluate_strategy
from services.research.portfolio_lab import backtest_pair, backtest_portfolio
from services.research.strategies import get_template

F = Division("F")
_ONE_HISTORY = "One instrument is one history. A strategy that worked once can stop working."
_TEST = (
    "Settings are tuned on the first 70% of the bars and judged on the rest, with charges, spread, and market impact"
)
_REPORT = {
    "strategy": "The rule that was tested and its settings",
    "unseen": "Results on the bars that were kept aside",
    "buy_and_hold": "Yearly return and largest fall of simply holding, over the same bars",
    "evidence": "some, weak, or none, from the lab's checks",
    "failed_checks": "Checks that the strategy did not pass",
}


def _test(
    ctx: AgentContext, strategies: Sequence[str], timeframe: Timeframe | None = None, count: int = 1500
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Test the rules, keep the one that did best on the *learning* bars, and return its full report and a summary."""
    series = ctx.bars(count, timeframe or ctx.timeframe)
    reports = []
    for name in strategies:
        ctx.check()
        try:
            reports.append((name, evaluate_strategy(series, ctx.instrument, get_template(name))))
        except InsufficientDataError as exc:
            ctx.warn(f"{name}: {exc.message}")
    if not reports:
        raise InsufficientDataError(f"These strategies need more {series.timeframe.value} bars than there are.")
    name, report = max(reports, key=lambda r: r[1]["in_sample"]["sharpe_ratio"] or -9.0)
    unseen, hold = report["out_of_sample"], report["benchmark"]
    summary = {
        "strategy": {"id": name, "settings": report["settings"], "timeframe": series.timeframe.value},
        "unseen": {
            k: unseen[k]
            for k in ("return_pct", "annual_return_pct", "sharpe_ratio", "max_drawdown_pct", "total_trades", "win_rate")
        },
        "buy_and_hold": {k: hold[k] for k in ("annual_return_pct", "max_drawdown_pct")},
        "evidence": report["verdict"]["evidence"],
        "failed_checks": [c["check"] for c in report["checks"] if not c["passed"]],
    }
    return report, summary


def _sentence(summary: dict[str, Any]) -> str:
    unseen = summary["unseen"]
    return (
        f"{get_template(summary['strategy']['id']).name} made {number(unseen['return_pct'], 1)}% on unseen bars in "
        f"{counted(unseen['total_trades'], 'trade')} (evidence: {summary['evidence']})"
    )


@F.agent(
    "trend_following_strategy",
    "Trend-following strategies",
    purpose="Tests following the trend and whether its few large wins pay for its many small losses.",
    method=_TEST + "; compares the average win with the average loss",
    minimum_bars=500,
    timeout=60,
    heavy=True,
    outputs={
        **_REPORT,
        "win_to_loss": "Average win divided by average loss",
        "needed_win_rate": "Share of winning trades needed to break even at that ratio",
        "best_tenth": "Share of all profit that came from the best tenth of the trades",
    },
    limits=("Long losing streaks are normal for trend following.", _ONE_HISTORY),
)
def trend_following_strategy(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    report, summary = _test(ctx, ("ema_crossover", "supertrend_follow"))
    results = sorted((t["net_profit"] for t in report["trades"]), reverse=True)
    wins, losses = [r for r in results if r > 0], [r for r in results if r < 0]
    ratio = float(np.mean(wins) / -np.mean(losses)) if wins and losses else None
    best = float(sum(results[: max(1, len(results) // 10)]) / sum(wins)) if wins else None
    text = _sentence(summary) + "."
    if ratio is not None:
        text += (
            f" Its average win is {ratio:.1f} times its average loss, so {percent(1 / (1 + ratio), 0)} wins are enough."
        )
    return AgentOutput(
        text,
        {
            **summary, "win_to_loss": ratio, "needed_win_rate": 1 / (1 + ratio) if ratio is not None else None,
            "best_tenth": best,
        },
    )  # fmt: skip


@F.agent(
    "momentum_strategy",
    "Momentum strategies",
    purpose="Tests buying what has risen, both for this instrument alone and for the best of its group.",
    method=_TEST + "; and the monthly rank correlation between past and next returns in the group",
    needs=(Need.BARS, Need.GROUP),
    minimum_bars=500,
    timeout=60,
    heavy=True,
    outputs={
        **_REPORT,
        "rank_now": "Place of this instrument in its group by 12-month return without the last month",
        "group_size": "Number of instruments compared",
        "group_link": "Average rank correlation between past and next-month returns",
        "group_link_t": "t-value of that average; beyond 2 is unlikely to be chance",
    },
    limits=("Momentum has suffered sudden crashes after market bottoms.", _ONE_HISTORY),
)
def momentum_strategy(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    _, summary = _test(ctx, ("time_series_momentum", "macd_momentum"))
    place = size = link = t_value = None
    group = [ctx.instrument.symbol, *ctx.peers(24)]
    try:
        # Six coins are listed, for example, and a ranking of so few says nothing.
        found = ctx.group(group, count=1000, minimum=8, minimum_bars=300)
        names, returns = aligned_returns(found, 290)
        levels = np.vstack([np.zeros(len(names)), np.cumsum(returns, axis=0)])
        score = levels[-22] - levels[max(0, len(levels) - 253)]
        place = int((score > score[names.index(ctx.instrument.symbol)]).sum()) + 1
        size = len(names)
        links = []
        for t in range(252, len(levels) - 21, 21):
            past, later = levels[t - 21] - levels[t - 252], levels[t + 21] - levels[t]
            ranks = [np.argsort(np.argsort(v)).astype(float) for v in (past, later)]
            links.append(float(np.corrcoef(ranks[0], ranks[1])[0, 1]))
        if len(links) >= 6:
            link = float(np.mean(links))
            t_value = link / (float(np.std(links, ddof=1)) / math.sqrt(len(links)))
    except InsufficientDataError as exc:
        if len(group) >= 8:
            ctx.warn(f"Its strength against others is not shown. {exc.message}")
    text = _sentence(summary) + "."
    if place is not None:
        text += f" By 12-month return it is number {place} of {size} in its group."
    return AgentOutput(
        text, {**summary, "rank_now": place, "group_size": size, "group_link": link, "group_link_t": t_value}
    )


@F.agent(
    "mean_reversion_strategy",
    "Mean-reversion strategies",
    purpose="Tests buying dips and selling rises, and whether that worked only in quiet, sideways markets.",
    method=_TEST + "; results are split by market condition",
    minimum_bars=500,
    timeout=60,
    heavy=True,
    outputs={
        **_REPORT,
        "by_condition": "Trades and average result in each market condition",
        "only_in_ranges": "Whether it earned in ranging markets and lost in trending ones",
        "average_bars_held": "Average number of bars in a trade",
    },
    limits=("Losses can be large when a dip keeps falling.", _ONE_HISTORY),
)
def mean_reversion_strategy(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    report, summary = _test(ctx, ("rsi_mean_reversion", "bollinger_reversion"))
    split = {k: {"trades": v["trades"], "average_r": v["average_r"]} for k, v in report["regimes"].items()}
    quiet = split.get("ranging", {}).get("average_r")
    trend = split.get("trending", {}).get("average_r")
    only = bool(quiet is not None and quiet > 0 and trend is not None and trend < 0)
    held = float(np.mean([t["bars"] for t in report["trades"]])) if report["trades"] else None
    text = _sentence(summary) + "."
    if only:
        text += " It earned in sideways markets and lost in trends, so it needs a filter for the market condition."
    return AgentOutput(text, {**summary, "by_condition": split, "only_in_ranges": only, "average_bars_held": held})


@F.agent(
    "breakout_strategy",
    "Breakout strategies",
    purpose="Tests buying new highs and measures how often breakouts turn out to be false.",
    method=_TEST + "; counts closes beyond a 20-bar range that return inside it within five bars",
    minimum_bars=500,
    timeout=60,
    heavy=True,
    outputs={
        **_REPORT,
        "breakouts": "Closes beyond the 20-bar range in the sample",
        "false_share": "Share that came back inside within five bars",
        "false_share_busy": "The same for breakouts with 1.5 times the usual volume",
    },
    limits=("Orders at obvious levels are often filled at worse prices than assumed.", _ONE_HISTORY),
)
def breakout_strategy(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars(1500)
    names = ["breakout_atr", "squeeze_breakout"] + (["volume_breakout"] if s.has_volume and s.volumes.sum() > 0 else [])
    _, summary = _test(ctx, names)
    top = np.concatenate([[np.nan], donchian(s.highs, s.lows, 20).upper[:-1]])
    broke = np.flatnonzero((s.closes[1:] > top[1:]) & ~(s.closes[:-1] > top[:-1])) + 1
    broke = broke[broke < len(s) - 5]
    failed = np.array([bool((s.closes[i + 1 : i + 6] < top[i]).any()) for i in broke], dtype=bool)
    usual = np.array([s.volumes[max(0, i - 20) : i].mean() for i in broke])
    busy = s.volumes[broke] > 1.5 * usual if len(broke) else np.array([], dtype=bool)
    share = float(failed.mean()) if len(failed) >= 5 else None
    busy_share = float(failed[busy].mean()) if busy.sum() >= 5 else None
    text = _sentence(summary) + "."
    if share is not None:
        text += f" {percent(share, 0)} of {len(broke)} breakouts to new highs failed within five bars."
    return AgentOutput(text, {**summary, "breakouts": len(broke), "false_share": share, "false_share_busy": busy_share})


@F.agent(
    "scalping_strategy",
    "Scalping",
    purpose="Answers first whether very short trades can pay at all here, given the costs.",
    method="Typical move over 1 to 12 five-minute bars against the full cost of a round trip, then a back-test",
    minimum_bars=200,
    timeout=60,
    heavy=True,
    outputs={
        "round_trip_cost": "Cost of buying and selling once, as a fraction of the price",
        "typical_moves": "Median absolute move for each holding time in minutes",
        "break_even_win_rate": "Share of wins needed when the target and the stop equal the typical one-hour move",
        "possible": "Whether that share is at most 60%",
        "test": "Back-test of a five-minute rule, when it is possible",
    },
    limits=("Assumes ordinary retail costs.", "Real scalping competes with firms that are far faster."),
)
def scalping_strategy(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars(1500, Timeframe.M5, minimum=200)
    price = float(s.closes[-1])
    quantity = max(
        ctx.instrument.min_quantity, ctx.instrument.lot_step * round(100_000 / price / ctx.instrument.lot_step)
    )
    cost = round_trip_cost_fraction(ctx.instrument, price, quantity)
    moves = {5 * n: float(np.median(np.abs(s.closes[n:] / s.closes[:-n] - 1))) for n in (1, 3, 6, 12)}
    needed = min(1.0, 0.5 + cost / (2 * moves[60])) if moves[60] > 0 else 1.0
    possible = needed <= 0.6
    test = None
    if possible:
        try:
            test = _test(ctx, ("scalping_reversion",), Timeframe.M5)[1]
        except JarvisError as exc:
            ctx.warn(exc.message)
    return AgentOutput(
        f"A round trip costs {percent(cost, 3)} and the usual one-hour move is {percent(moves[60], 3)}. Trades would "
        "have "
        f"to win {percent(needed, 0)} of the time, so scalping is "
        f"{'possible in principle' if possible else 'not worth trying'} here.",
        {
            "round_trip_cost": cost, "typical_moves": moves, "break_even_win_rate": needed, "possible": possible,
            "test": test,
        },
    )  # fmt: skip


@F.agent(
    "intraday_strategy",
    "Intraday strategies",
    purpose="Tests rules that are flat at the end of the day, and shows at what time of day the market moves.",
    method=_TEST + " on 15-minute bars; average movement for each time of day",
    minimum_bars=400,
    timeout=60,
    heavy=True,
    outputs={
        **_REPORT,
        "by_time": "Average size of a 15-minute move for each local time of day",
        "busiest": "Local time with the largest moves",
    },
    limits=("Intraday history is short at free sources, so few market conditions are covered.", _ONE_HISTORY),
)
def intraday_strategy(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    if ctx.instrument.calendar.kind == "continuous":
        raise NotApplicable("These rules use the opening and close of the day, and this market never closes.")
    s = ctx.bars(3000, Timeframe.M15, minimum=400)
    _, summary = _test(ctx, ("opening_range_breakout", "vwap_reversion"), Timeframe.M15, 3000)
    zone = ctx.instrument.calendar.tz
    sizes: dict[str, list[float]] = {}
    for bar in s.candles:
        sizes.setdefault(bar.timestamp.astimezone(zone).strftime("%H:%M"), []).append(abs(bar.close / bar.open - 1))
    clock = {k: float(np.mean(v)) for k, v in sorted(sizes.items()) if len(v) >= 5}
    busiest = max(clock, key=lambda k: clock[k]) if clock else None
    return AgentOutput(
        f"{_sentence(summary)}. The market moves most at {busiest}.",
        {**summary, "by_time": clock, "busiest": busiest},
    )


@F.agent(
    "swing_strategy",
    "Swing strategies",
    purpose="Tests holding for days, and how much of the risk comes while the market is closed.",
    method=_TEST + "; average path of the price after each entry, and overnight against daytime movement",
    minimum_bars=500,
    timeout=60,
    heavy=True,
    outputs={
        **_REPORT,
        "after_entry": "Average result after holding for 1, 3, 5, 10, and 15 bars from each entry",
        "best_holding": "Holding time with the best average, which is in-sample and only a hint",
        "overnight_share": "Share of the movement between close and open; none for a market that never closes",
    },
    limits=("Stops do not protect against a gap at the open.", _ONE_HISTORY),
)
def swing_strategy(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.daily(1500, minimum=500)
    report, summary = _test(ctx, ("swing_pullback",), Timeframe.D1)
    where = {c.timestamp.isoformat(): i for i, c in enumerate(s.candles)}
    entries = [
        (where[t["entry_time"]], 1 if t["side"] == "long" else -1) for t in report["trades"] if t["entry_time"] in where
    ]
    after: dict[int, float] = {}
    for n in (1, 3, 5, 10, 15):
        path = [side * (s.closes[i + n - 1] / s.opens[i] - 1) for i, side in entries if i + n - 1 < len(s)]
        if len(path) >= 5:
            after[n] = float(np.mean(path))
    best = max(after, key=lambda k: after[k]) if after else None
    share = None
    if ctx.instrument.calendar.kind != "continuous" and has_range(s):
        night, day = np.log(s.opens[1:] / s.closes[:-1]), np.log(s.closes[1:] / s.opens[1:])
        share = float(night.var() / (night.var() + day.var()))
    return AgentOutput(
        f"{_sentence(summary)}."
        + ("" if share is None else f" {percent(share, 0)} of the movement happens while the market is closed."),
        {**summary, "after_entry": after, "best_holding": best, "overnight_share": share},
    )


@F.agent(
    "position_strategy",
    "Position trading",
    purpose="Tests holding for months with a trend filter against simply holding all the time.",
    method=_TEST + " on daily bars; compares the largest fall and the longest time below a high",
    minimum_bars=700,
    timeout=60,
    heavy=True,
    outputs={
        **_REPORT,
        "fall_avoided": "Largest fall of holding minus that of the strategy, in points",
        "return_given_up": "Yearly return of holding minus that of the strategy, in points",
        "longest_wait": "Bars that holding spent below an old high, at most",
        "above_200_day": "Whether the filter would be invested now",
    },
    limits=("A few trades in many years prove little.", "Dividends are not included on either side.", _ONE_HISTORY),
)
def position_strategy(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.daily(3000, minimum=700)
    report, summary = _test(ctx, ("position_trend",), Timeframe.D1, 3000)
    unseen, hold = report["out_of_sample"], report["benchmark"]
    avoided = float(hold["max_drawdown_pct"] - unseen["max_drawdown_pct"])
    given = float((hold["annual_return_pct"] or 0) - (unseen["annual_return_pct"] or 0))
    invested = bool(s.closes[-1] > s.closes[-200:].mean())
    return AgentOutput(
        f"{_sentence(summary)}. Against holding, its largest fall was {abs(avoided):.0f} points "
        f"{'smaller' if avoided > 0 else 'larger'} and its yearly return {abs(given):.0f} points "
        f"{'lower' if given > 0 else 'higher'}.",
        {
            **summary, "fall_avoided": avoided, "return_given_up": given, "longest_wait": hold["longest_drawdown_bars"],
            "above_200_day": invested,
        },
    )  # fmt: skip


class OptionParams(AgentParams):
    days: int = Field(default=30, ge=1, le=365, description="Calendar days to expiry")
    implied_volatility: float | None = Field(default=None, gt=0, le=5, description="Market volatility, if you know it")
    interest_rate: float = Field(default=0.065, ge=-0.05, le=0.5, description="Yearly interest rate")


@F.agent(
    "options_strategy",
    "Option strategies",
    purpose="Compares four classic option positions: cost, largest loss, break-even, and chance of profit.",
    method="Black-Scholes prices; results in today's money from 5,000 replays of past returns without a trend. If you "
    "enter no market volatility, the replays have the same volatility as the prices",
    params=OptionParams,
    minimum_bars=250,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "volatility_used": "Volatility for the prices and where it comes from",
        "positions": "Each position: cost, largest loss, break-even prices, chance of profit, average result",
        "best_average": "Position with the best average result in the replays",
    },
    limits=(
        "There is no free history of option prices, so option strategies cannot be back-tested here.",
        "Real premiums are usually higher than the ones from past volatility, which hurts buyers.",
    ),
)
def options_strategy(ctx: AgentContext, params: OptionParams) -> AgentOutput:
    s = ctx.daily(500, minimum=250)
    spot, years = float(s.closes[-1]), params.days / 365.0
    yearly = volatility.annualisation(s, ctx.instrument.calendar)
    past = volatility.yang_zhang(s.tail(60)) * yearly
    sigma, moves = params.implied_volatility or past, log_returns(s)
    if not params.implied_volatility:
        # Prices and outcomes with one volatility. Otherwise a wild month alone would make selling options look good.
        moves = moves * (past / (float(moves.std(ddof=1)) * yearly))
    step = 10 ** max(-2, math.floor(math.log10(spot)) - 2) * 5
    at, above, below = (round(spot * m / step) * step for m in (1.0, 1.05, 0.95))

    def premium(strike: float, is_call: bool) -> float:
        return derivatives.black_scholes(spot, strike, years, sigma, rate=params.interest_rate, is_call=is_call).price

    call, put, high, low = premium(at, True), premium(at, False), premium(above, True), premium(below, False)
    leg = derivatives.OptionLeg
    bars = max(1, round(params.days * ctx.instrument.calendar.periods_per_year(Timeframe.D1) / 365))
    # The replays grow at the interest rate, as option prices assume, and results are counted in today's money.
    interest = math.exp(params.interest_rate * years)
    # The moves already have the volatility of the prices, so they are replayed as they are.
    ends = montecarlo.simulate_paths(moves, bars, paths=5_000, method="block_bootstrap", drift=0.0)[:, -1]
    ends *= spot * interest / float(ends.mean())

    def outcome(legs: list[derivatives.OptionLeg], shares: float, prices: FloatArray, growth: float) -> FloatArray:
        paid = sum(x.quantity * x.premium for x in legs)
        worth = np.array(derivatives.option_payoff(legs, prices.tolist())) + paid + shares * prices
        return np.asarray(worth / growth - paid - shares * spot, dtype=np.float64)

    built: dict[str, tuple[list[derivatives.OptionLeg], float]] = {
        "covered_call": ([leg(True, above, -1, high)], 1.0),
        "protective_put": ([leg(False, below, 1, low)], 1.0),
        "straddle": ([leg(True, at, 1, call), leg(False, at, 1, put)], 0.0),
        "call_spread": ([leg(True, at, 1, call), leg(True, above, -1, high)], 0.0),
    }
    rows = []
    grid = np.linspace(0.0, spot * 3, 3001)
    for name, (legs, shares) in built.items():
        result, shape = outcome(legs, shares, ends, interest), outcome(legs, shares, grid, 1.0)
        crossing = np.flatnonzero(np.sign(shape[1:]) * np.sign(shape[:-1]) < 0)
        rows.append(
            {
                "position": name, "net_premium": float(sum(x.quantity * x.premium for x in legs)),
                "largest_loss": float(-shape.min()), "break_even": [float(grid[i]) for i in crossing],
                "chance_of_profit": float(np.mean(result > 0)), "average_result": float(result.mean()),
                "strikes": [x.strike for x in legs], "holds_shares": shares > 0,
            }
        )  # fmt: skip
    best = max(rows, key=lambda r: float(str(r["average_result"])))
    likely = max(rows, key=lambda r: float(str(r["chance_of_profit"])))
    source = "entered by you" if params.implied_volatility else "past 60 days"
    item = ctx.instrument
    unit = "share" if item.quantity_unit == "shares" else item.base_currency or "unit"
    if params.implied_volatility:
        text = (
            f"With {percent(sigma, 0)} volatility ({source}), the {str(best['position']).replace('_', ' ')} has the "
            f"best average result over {params.days} days ({ctx.price(float(str(best['average_result'])))} "
            f"{item.quote_currency} for each {unit})."
        )
    else:
        text = (
            f"With prices from the {percent(sigma, 0)} volatility of the {source}, no position has an edge. The "
            f"{str(likely['position']).replace('_', ' ')} makes money most often "
            f"({percent(float(str(likely['chance_of_profit'])), 0)} of replays) but can lose "
            f"{ctx.price(float(str(likely['largest_loss'])))} {item.quote_currency} for each {unit}. Enter the "
            "volatility of the option market to compare its prices."
        )
    return AgentOutput(
        text,
        {"volatility_used": {"value": sigma, "source": source}, "positions": rows, "best_average": best["position"]},
    )


#: The future that belongs to an index.
_FUTURES = {"NIFTY50": "NIFTYFUT", "BANKNIFTY": "BANKNIFTYFUT", "US500": "ES", "NDX": "NQ"}


class FutureParams(AgentParams):
    days: int = Field(default=30, ge=1, le=400, description="Days until the future expires")
    interest_rate: float = Field(default=0.065, ge=-0.05, le=0.5, description="Yearly interest rate")
    income_yield: float = Field(default=0.012, ge=0, le=0.3, description="Yearly dividends or income of the index")
    capital: float = Field(default=1_000_000, gt=0, le=1e13, description="Money available for the trade")


@F.agent(
    "futures_strategy",
    "Futures strategies",
    purpose="Shows what one futures contract really means: its size, fair price, leverage, and distance to ruin.",
    method="Cost-of-carry price, contract size from the exchange, and past daily moves against the capital",
    params=FutureParams,
    minimum_bars=250,
    outputs={
        "contract": "The contract and how many units it covers",
        "fair_price": "Price that interest and dividends justify",
        "contract_value": "Value that one contract controls",
        "leverage": "That value divided by your capital",
        "bad_day": "Loss of one contract on one of the worst 1% of past days",
        "days_to_lose_half": "How many such days in a row would take half of the capital",
        "roll_cost": "Yearly cost of keeping the position by moving to the next contract",
    },
    limits=("No free source for Indian futures prices is connected, so the market price is not compared.",),
)
def futures_strategy(ctx: AgentContext, params: FutureParams) -> AgentOutput:
    name = _FUTURES.get(ctx.instrument.symbol)
    if name is None:
        raise NotApplicable("Choose an index that has a future: NIFTY50, BANKNIFTY, US500, or NDX.")
    contract = get_instrument(name)
    s = ctx.daily(750, minimum=250)
    spot = float(s.closes[-1])
    fair = derivatives.futures_fair_value(
        spot, params.days / 365, params.interest_rate, income_yield=params.income_yield
    )
    value = spot * contract.contract_size
    worst = float(-np.quantile(log_returns(s), 0.01))
    bad = value * -math.expm1(-worst)
    leverage = value / params.capital
    days = math.ceil(0.5 * params.capital / bad) if bad > 0 else None
    return AgentOutput(
        f"One {contract.name} contract controls {value:,.0f} {contract.quote_currency}, {leverage:.1f} times your "
        "capital. "
        f"On one of the worst 1% of days it would lose about {bad:,.0f}.",
        {
            "contract": {"symbol": name, "units": contract.contract_size}, "fair_price": fair, "contract_value": value,
            "leverage": leverage, "bad_day": bad, "days_to_lose_half": days,
            "roll_cost": params.interest_rate - params.income_yield,
        },
        warnings=["One contract is larger than your capital."] if leverage > 1 else [],
    )  # fmt: skip


class PairParams(AgentParams):
    partner: str | None = Field(
        default=None, max_length=32, description="The second instrument; empty to search for one"
    )


@F.agent(
    "pairs_trading_strategy",
    "Pairs trading",
    purpose="Back-tests trading the gap between this instrument and a partner, with costs on both sides.",
    method="Hedge ratio from the first 250 bars; entries at two deviations; judged on the bars after that",
    needs=(Need.BARS, Need.GROUP),
    params=PairParams,
    minimum_bars=400,
    timeout=60,
    heavy=True,
    outputs={
        "partner": "The second instrument",
        "related": "Whether the two were in a stable relation in the learning bars",
        "result": "Return, Sharpe ratio, largest fall, and number of trades after costs",
        "costs": "Total costs in the quote currency",
        "tradable": "Whether both sides may be sold short",
        "searched": "How many partners were tried",
    },
    limits=("Shares cannot be sold short overnight in the Indian cash market.", _ONE_HISTORY),
)
def pairs_trading_strategy(ctx: AgentContext, params: PairParams) -> AgentOutput:
    symbol = ctx.instrument.symbol
    partners = [get_instrument(params.partner).symbol] if params.partner else ctx.peers(12)
    if symbol in partners:
        raise NeedsInput("Choose a partner that is a different instrument.")
    found = ctx.group([symbol, *partners], count=1000, minimum=2, minimum_bars=400)
    base = found.pop(symbol, None)
    if base is None:
        raise InsufficientDataError(ctx.missing.get(symbol, "This instrument has too little history."))
    tested = {}
    for name, other in found.items():
        ctx.check()
        shared = sorted(set(base.epochs.tolist()) & set(other.epochs.tolist()))[:250]
        y, x = (np.log(s.closes[np.isin(s.epochs, shared)]) for s in (base, other))
        # The partner is chosen on the learning bars only, so that the test stays honest.
        tested[name] = statistics.engle_granger(y, x).test
    for name in sorted(tested, key=lambda n: tested[n].statistic):
        try:
            report = backtest_pair(base, found[name], (ctx.instrument, get_instrument(name)))
        except InvalidRequestError:
            continue
        metrics = report["metrics"]
        result = {k: metrics[k] for k in ("return_pct", "sharpe_ratio", "max_drawdown_pct", "total_trades")}
        # The best of several partners looks related by luck alone, so a search needs the stricter level.
        found_by_search = len(tested) > 1 and tested[name].statistic >= tested[name].critical_1
        related = report["related_in_training"] and not found_by_search
        return AgentOutput(
            f"Trading {symbol} against {name} made {number(result['return_pct'], 1)}% after costs in "
            f"{counted(result['total_trades'], 'trade')}"
            + ("." if related else ", although the two were not in a proven stable relation."),
            {
                "partner": name, "related": related, "result": result,
                "costs": report["total_costs"], "tradable": report["tradable"], "searched": len(tested),
            },
            warnings=[] if report["tradable"] else [report["limitations"][0]],
        )  # fmt: skip
    raise InsufficientDataError("None of the partners moves together with this instrument.")


@F.agent(
    "portfolio_strategy",
    "Portfolio strategies",
    purpose="Compares ways to spread money over the group: equal parts, by risk, or with least movement.",
    method="Back-test with monthly changes and costs for each method, always using past data only for the weights",
    needs=(Need.BARS, Need.GROUP),
    minimum_bars=300,
    timeout=60,
    heavy=True,
    outputs={
        "methods": "Yearly return, volatility, Sharpe ratio, largest fall, and yearly turnover of each method",
        "calmest": "Method with the smallest largest fall",
        "best_sharpe": "Method with the best return for its risk, in-sample",
        "instruments": "What the portfolio held",
    },
    limits=(
        "The group is made of instruments that are large today, which flatters every method.",
        "The best method of the past is often not the best one later.",
    ),
)
def portfolio_strategy(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    found = ctx.group([ctx.instrument.symbol, *ctx.peers(9)], count=750, minimum=3, minimum_bars=300)
    items = {n: get_instrument(n) for n in found}
    rows = []
    for method in ("equal_weight", "inverse_volatility", "risk_parity", "minimum_variance"):
        ctx.check()
        done = backtest_portfolio(found, items, method=method)
        m = done.metrics
        rows.append(
            {
                "method": method, "annual_return_pct": m["annual_return_pct"],
                "annual_volatility_pct": m["annual_volatility_pct"], "sharpe_ratio": m["sharpe_ratio"],
                "max_drawdown_pct": m["max_drawdown_pct"], "yearly_turnover": done.yearly_turnover,
            }
        )  # fmt: skip
    calm = min(rows, key=lambda r: r["max_drawdown_pct"])
    best = max(rows, key=lambda r: r["sharpe_ratio"] if r["sharpe_ratio"] is not None else -9)
    calmest, strongest = (str(r["method"]).replace("_", " ") for r in (calm, best))
    fall = f"the smallest fall ({number(calm['max_drawdown_pct'], 1)}%)"
    return AgentOutput(
        f"Of four ways to hold {len(found)} instruments, "
        + (
            f"{calmest} had both {fall} and the best return for its risk."
            if calm is best
            else f"{calmest} had {fall} and {strongest} the best return for its risk."
        ),
        {"methods": rows, "calmest": calm["method"], "best_sharpe": best["method"], "instruments": list(found)},
    )
