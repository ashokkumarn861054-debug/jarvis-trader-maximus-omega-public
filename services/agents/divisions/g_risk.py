"""Division G: portfolio and risk. These agents measure and warn. The limits themselves live in the risk layer."""

from __future__ import annotations

import math
from typing import Literal

import numpy as np
from pydantic import Field

from core.contracts.market import FloatArray
from core.contracts.schemas import MAX_ORDER_QUANTITY
from core.contracts.vocabulary import EvidenceLabel, Timeframe
from core.exceptions import InsufficientDataError
from services.agents.framework import AgentContext, AgentOutput, AgentParams, Division, Need, NeedsInput, NotApplicable
from services.agents.tools import aligned_returns, last, log_returns, number, percent
from services.markets.instruments import get_instrument
from services.quantitative import portfolio, tails, volatility
from services.quantitative.indicators import atr
from services.risk import analytics
from services.risk.analytics import Holding

G = Division("G")
_BOOK = (Need.ACCOUNT, Need.GROUP)
_PAPER = "Looks at your paper account only."


def _equity(ctx: AgentContext) -> tuple[float, str]:
    view = ctx.account.portfolio()
    if view["equity"] is None:
        raise InsufficientDataError(f"Prices are missing for {', '.join(view['unpriced_symbols'][:3])}.")
    return float(view["equity"]), str(view["currency"])


def _holdings(ctx: AgentContext) -> list[Holding]:
    held = ctx.account.holdings()
    if not held:
        raise NotApplicable("The paper account has no open positions, so there is no such risk to measure.")
    return held


def _returns(ctx: AgentContext, held: list[Holding]) -> dict[str, FloatArray]:
    found = ctx.group(sorted({h.symbol for h in held}), count=520, minimum=1, minimum_bars=60)
    if ctx.missing:
        ctx.warn(f"Left out for lack of prices: {', '.join(ctx.missing)}.")
    if len(found) == 1:
        return {name: log_returns(series) for name, series in found.items()}
    names, table = aligned_returns(found, 60)
    return {name: table[:, i] for i, name in enumerate(names)}


def _account_returns(ctx: AgentContext) -> tuple[FloatArray, float, str]:
    """What today's positions would have returned on each past day, as a share of the account."""
    held = _holdings(ctx)
    equity, currency = _equity(ctx)
    returns = _returns(ctx, held)
    known = [h for h in held if h.symbol in returns]
    return analytics.portfolio_returns(known, equity, returns), equity, currency


class SizeParams(AgentParams):
    entry: float | None = Field(default=None, gt=0, description="Entry price; empty for the last close")
    stop: float | None = Field(default=None, gt=0, description="Stop price; empty for two average ranges away")
    risk: float = Field(default=0.01, gt=0, le=0.05, description="Share of the account to lose at the stop")


@G.agent(
    "position_sizing",
    "Position sizing",
    purpose="Works out how much to buy so that a stop costs a fixed small part of the account.",
    method="Risk divided by the distance to the stop, then cut to the largest position the limits allow",
    needs=(Need.BARS, Need.ACCOUNT),
    params=SizeParams,
    minimum_bars=20,
    outputs={
        "quantity": "Quantity that fits the risk and the limits",
        "entry": "Entry price used",
        "stop": "Stop price used",
        "loss_at_stop": "Loss at the stop in the account's currency, without slippage",
        "value": "Value of the position in the account's currency",
        "cut_by_limit": "Whether the position limit made it smaller",
    },
    limits=("A gap can jump over the stop, and the loss is then larger.", _PAPER),
)
def position_sizing(ctx: AgentContext, params: SizeParams) -> AgentOutput:
    s = ctx.daily(60, minimum=20)
    item = ctx.instrument
    entry = params.entry or float(s.closes[-1])
    stop = params.stop or item.round_price(entry - 2 * last(atr(s.highs, s.lows, s.closes)))
    if stop == entry or stop <= 0:
        raise NeedsInput("The stop must be above zero and differ from the entry price.")
    equity, currency = _equity(ctx)
    limits = ctx.account.limits()
    rate = ctx.account.rate(item.quote_currency)
    unit = item.contract_size * rate
    share = min(params.risk, limits.max_risk_per_trade_pct)
    wanted = portfolio.fixed_fractional_size(equity, share, entry, stop, unit)
    held = sum(abs(h.value) for h in ctx.account.holdings() if h.issuer == item.issuer)
    most = max(0.0, limits.max_symbol_exposure_pct * equity - held) / (entry * unit)
    quantity = portfolio.round_down(min(wanted, most), item.lot_step)
    if quantity < item.min_quantity:
        least = f"Even the smallest quantity ({item.sized(item.min_quantity)})"
        limit = f"the limit of {percent(limits.max_symbol_exposure_pct, 0)} of the account in one instrument"
        if wanted < item.min_quantity:
            why = f"{least} risks more than {percent(share)} of the account, so this trade does not fit."
        elif held > 0:
            why = f"You already hold so much of {item.symbol} that {limit} leaves no room for more."
        else:
            why = f"{least} is worth more than {limit} allows."
        return AgentOutput(
            why,
            {
                "quantity": 0.0, "entry": entry, "stop": stop, "loss_at_stop": 0.0, "value": 0.0,
                "cut_by_limit": most < wanted,
            },
        )  # fmt: skip
    loss = quantity * abs(entry - stop) * unit
    return AgentOutput(
        f"{item.sized(quantity)} at {ctx.price(entry)} with a stop at {ctx.price(stop)} would lose "
        f"{loss:,.0f} {currency} at the stop, {percent(loss / equity, 2)} of the account.",
        {
            "quantity": quantity, "entry": entry, "stop": stop, "loss_at_stop": loss, "value": quantity * entry * unit,
            "cut_by_limit": most < wanted,
        },
        warnings=[f"The limit of {percent(limits.max_symbol_exposure_pct, 0)} in one instrument made it smaller."]
        if most < wanted else [],
    )  # fmt: skip


class AllocationParams(AgentParams):
    symbols: list[str] = Field(default_factory=list, max_length=25, description="Instruments; empty for the market's")
    method: Literal["risk_parity", "equal_weight", "inverse_volatility", "minimum_variance", "hierarchical"] = Field(
        default="risk_parity", description="How to spread the money"
    )


@G.agent(
    "portfolio_allocation",
    "Portfolio allocation",
    purpose="Suggests how to spread money over several instruments so that none dominates the risk.",
    method="Weights from a year of returns with shrunk correlations and a ceiling from your own limits",
    needs=(Need.GROUP, Need.ACCOUNT),
    params=AllocationParams,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "weights": "Share of the money for each instrument",
        "amounts": "The same in the account's currency",
        "risk_shares": "Part of the total risk that each one brings",
        "volatility": "Expected yearly volatility of the mix",
        "ceiling": "Largest share that your limits allow",
    },
    limits=("Weights rely on past volatility and correlation, which change.", _PAPER),
)
def portfolio_allocation(ctx: AgentContext, params: AllocationParams) -> AgentOutput:
    symbols = [get_instrument(x).symbol for x in params.symbols] or [ctx.instrument.symbol, *ctx.peers(9)]
    found = ctx.group(symbols, count=260, minimum=2, minimum_bars=100)
    names, table = aligned_returns(found, 90)
    equity, currency = _equity(ctx)
    ceiling = max(ctx.account.limits().max_symbol_exposure_pct, 1.0 / len(names) + 1e-9)
    plan = portfolio.allocate(table, names, method=params.method, ceiling=ceiling)
    weights = plan["weights"]
    top = max(weights, key=lambda k: weights[k])
    return AgentOutput(
        f"Spread over {len(names)} instruments by {params.method.replace('_', ' ')}, the largest part goes to {top} "
        f"({percent(weights[top], 0)}), with {percent(plan['annual_volatility'], 0)} yearly volatility.",
        {
            "weights": weights, "amounts": {k: round(v * equity, 2) for k, v in weights.items()},
            "risk_shares": plan["risk_contributions"], "volatility": plan["annual_volatility"], "ceiling": ceiling,
        },
        warnings=[f"Left out for lack of prices: {', '.join(ctx.missing)}."] if ctx.missing else [],
    )  # fmt: skip


@G.agent(
    "exposure_monitoring",
    "Exposure",
    purpose="Shows how much money is at work, long and short, by market, currency, and sector.",
    method="Adds up the values of open positions and compares each total with its limit",
    needs=(Need.ACCOUNT,),
    outputs={
        "exposure": "Long, short, and net totals, and the split by market, currency, and sector",
        "limit_use": "Used share of the sector limit and of the total limit",
        "over_limit": "Limits that are exceeded at present prices",
    },
    limits=("Waiting orders are not included.", _PAPER),
)
def exposure_monitoring(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    held = _holdings(ctx)
    equity, _ = _equity(ctx)
    limits = ctx.account.limits()
    view = analytics.exposure(held, equity)
    sectors = {k: abs(v) for k, v in view["by_sector"].items() if k and k != "unknown"}
    use = {
        "total": view["gross_share"] / limits.max_gross_exposure_multiple,
        "largest_sector": max(sectors.values(), default=0.0) / limits.max_sector_exposure_pct,
    }
    over = [k for k, v in use.items() if v > 1]
    top = max(sectors, key=lambda k: sectors[k]) if sectors else None
    return AgentOutput(
        f"{percent(view['gross_share'], 0)} of the account is in the market"
        + (f", most of it in {top} ({percent(sectors[top], 0)})." if top else "."),
        {"exposure": view, "limit_use": use, "over_limit": over},
        warnings=[f"Over the limit: {', '.join(o.replace('_', ' ') for o in over)}."] if over else [],
    )


class TargetParams(AgentParams):
    target: float = Field(default=0.15, gt=0, le=1, description="Yearly volatility you accept for the whole account")


@G.agent(
    "volatility_adjusted_risk",
    "Volatility-adjusted size",
    purpose="Says how large a position may be when wild instruments should get less money than calm ones.",
    method="Position value times expected volatility equals the accepted volatility of the account",
    needs=(Need.BARS, Need.ACCOUNT),
    params=TargetParams,
    minimum_bars=80,
    outputs={
        "expected_volatility": "Expected yearly volatility of this instrument",
        "quantity": "Quantity that alone gives the account the accepted volatility",
        "share_of_account": "Its value as a share of the account",
        "calm_or_wild": "Whether it is more volatile now than usual",
        "positions": "Open positions with the volatility that each brings to the account",
    },
    limits=("Several positions at once add up, so each must be smaller than shown here.", _PAPER),
)
def volatility_adjusted_risk(ctx: AgentContext, params: TargetParams) -> AgentOutput:
    s = ctx.daily(300, minimum=80)
    item = ctx.instrument
    year = item.calendar.periods_per_year(Timeframe.D1)
    r = log_returns(s)
    expected = math.sqrt(volatility.ewma_next_variance(r) * year)
    usual = float(r.std(ddof=1)) * math.sqrt(year)
    equity, _ = _equity(ctx)
    price, unit = float(s.closes[-1]), item.contract_size * ctx.account.rate(item.quote_currency)
    raw = portfolio.volatility_target_size(equity, params.target, expected, price, unit)
    quantity = portfolio.round_down(min(raw, item.max_quantity), item.lot_step)
    share = quantity * price * unit / equity
    rows = []
    for h in ctx.account.holdings():
        if h.symbol == item.symbol:
            rows.append({"symbol": h.symbol, "volatility_brought": abs(h.value) / equity * expected})
    allowed = ctx.account.limits().max_symbol_exposure_pct
    if share > allowed:
        ctx.warn(f"Your limit for one instrument is {percent(allowed, 0)} of the account, so an order must be smaller.")
    return AgentOutput(
        f"{item.symbol} is expected to move {percent(expected, 0)} a year. {item.sized(quantity)} "
        f"({percent(share, 0)} of the account) would alone bring the accepted {percent(params.target, 0)}.",
        {
            "expected_volatility": expected, "quantity": quantity, "share_of_account": share,
            "calm_or_wild": "wilder than usual" if expected > 1.2 * usual else (
                "calmer than usual" if expected < 0.8 * usual else "as usual"
            ),
            "positions": rows,
        },
    )  # fmt: skip


@G.agent(
    "value_at_risk",
    "Value at risk",
    purpose="Answers: how much could the open positions lose on a bad day, and has that estimate held up?",
    method="Four estimates from two years of returns, and a count of past days that were worse than predicted",
    needs=_BOOK,
    outputs={
        "estimates": "Loss that 95% of days stay below, by four methods, in the account's currency",
        "largest": "The largest of the four",
        "share_of_account": "It as a share of the account",
        "check": "Test of the estimate on past days",
    },
    limits=("One day in twenty is worse than this, sometimes far worse.", _PAPER),
)
def value_at_risk(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    held = _holdings(ctx)
    equity, currency = _equity(ctx)
    returns = _returns(ctx, held)
    view = analytics.value_at_risk([h for h in held if h.symbol in returns], equity, returns)
    largest = float(max(view["value_at_risk"].values()))
    past = analytics.portfolio_returns([h for h in held if h.symbol in returns], equity, returns)
    check = None
    if len(past) >= 300:
        window = 200
        predicted = np.array([tails.historical_var(past[i - window : i]) for i in range(window, len(past))])
        check = tails.backtest_var(past[window:], predicted).as_dict()
    text = f"On 19 of 20 days the loss should stay below {largest:,.0f} {currency} ({percent(largest / equity)})."
    if check is not None:
        text += f" In the past the estimate was {'reliable' if check['acceptable'] else 'not reliable'}."
    return AgentOutput(
        text,
        {
            "estimates": view["value_at_risk"], "largest": largest, "share_of_account": largest / equity,
            "check": check,
        },
    )  # fmt: skip


@G.agent(
    "conditional_value_at_risk",
    "Value at risk in today's market",
    purpose="Adjusts the loss estimate to how nervous the market is today instead of to the average day.",
    method="Past returns are scaled from the volatility of their day to today's (filtered historical simulation)",
    needs=_BOOK,
    outputs={
        "loss_level": "Loss that 95% of days like today stay below",
        "average_beyond": "Average loss on the days beyond that level",
        "ordinary_level": "The same level without the adjustment",
        "nervousness": "Today's volatility divided by the usual one",
    },
    limits=("Volatility can jump from one day to the next.", _PAPER),
)
def conditional_value_at_risk(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    r, equity, currency = _account_returns(ctx)
    if len(r) < 120:
        raise InsufficientDataError("This needs 120 days on which all positions have prices.")
    spread = np.sqrt(np.maximum(volatility.ewma_variance(r), 1e-16))
    today = math.sqrt(volatility.ewma_next_variance(r))
    scaled = (r / spread)[30:] * today  # the first values only warm the estimate up
    level, beyond = tails.historical_var(scaled), tails.expected_shortfall(scaled)
    usual = float(r.std(ddof=1))
    return AgentOutput(
        f"In today's market 19 of 20 days should lose less than {level * equity:,.0f} {currency}, and the worse ones "
        f"about {beyond * equity:,.0f}. The market is {today / usual:.1f} times as nervous as usual.",
        {
            "loss_level": level * equity, "average_beyond": beyond * equity,
            "ordinary_level": tails.historical_var(r) * equity, "nervousness": today / usual,
        },
        warnings=["Risk is clearly above normal today."] if today > 1.5 * usual else [],
    )  # fmt: skip


@G.agent(
    "expected_shortfall",
    "Expected shortfall",
    purpose="Shows the average loss of the worst days and which position causes most of it.",
    method="Average of the worst 5% of past days for today's positions, split between the positions",
    needs=_BOOK,
    outputs={
        "average_worst": "Average loss on the worst 5% of days, in the account's currency",
        "share_of_account": "It as a share of the account",
        "by_position": "Part of it that each position causes; negative parts reduce the loss",
        "main_cause": "Position with the largest part",
    },
    limits=("Uses at most two years. Worse days may lie further back.", _PAPER),
)
def expected_shortfall(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    held = _holdings(ctx)
    equity, currency = _equity(ctx)
    returns = _returns(ctx, held)
    known = [h for h in held if h.symbol in returns]
    size = min(len(returns[h.symbol]) for h in known)
    parts = np.column_stack([h.value * np.expm1(returns[h.symbol][-size:]) for h in known])
    total = parts.sum(axis=1)
    count = max(3, math.ceil(0.05 * size))
    worst = np.argsort(total)[:count]
    average = float(-total[worst].mean())
    split: dict[str, float] = {}
    for i, h in enumerate(known):
        split[h.symbol] = split.get(h.symbol, 0.0) + float(-parts[worst, i].mean())
    cause = max(split, key=lambda k: split[k])
    return AgentOutput(
        f"On the worst {count} of {size} past days today's positions would have lost {average:,.0f} {currency} on "
        f"average, {percent(split[cause] / average if average > 0 else None, 0)} of it from {cause}.",
        {
            "average_worst": average, "share_of_account": average / equity, "by_position": split, "main_cause": cause,
        },
    )  # fmt: skip


@G.agent(
    "drawdown_monitoring",
    "Drawdown",
    purpose="Follows how far the account is below its best value and how close it is to the limit.",
    method="Account value against its peak, the balance history from the ledger, and the gain needed to recover",
    needs=(Need.ACCOUNT,),
    outputs={
        "drawdown": "Present distance below the peak",
        "limit": "Distance at which new trades stop",
        "used": "Share of the limit that is used",
        "gain_needed": "Gain needed to return to the peak",
        "worst_so_far": "Largest fall of the balance after closed trades",
    },
    limits=("Open positions are valued at the last known price.", _PAPER),
)
def drawdown_monitoring(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    view = ctx.account.portfolio()
    equity, currency = _equity(ctx)
    peak = max(float(view["peak_equity"]), equity)
    down = 1 - equity / peak
    limit = ctx.account.limits().max_total_drawdown_pct
    history = [float(r["balance_after"]) for r in reversed(ctx.account.ledger())]
    worst = tails.drawdown(np.array(history)).depth if len(history) >= 2 else 0.0
    used = down / limit
    text = f"The account is at its peak of {peak:,.0f} {currency}."
    if down > 0:
        text = (
            f"The account is {percent(down)} below its peak of {peak:,.0f} {currency}, which uses {percent(used, 0)} "
            f"of the {percent(limit, 0)} limit. It must gain {percent(1 / (1 - down) - 1)} to recover."
        )
    return AgentOutput(
        text,
        {"drawdown": down, "limit": limit, "used": used, "gain_needed": 1 / (1 - down) - 1, "worst_so_far": worst},
        warnings=["New trades are refused until the account recovers."] if used >= 1 else (
            ["More than three quarters of the limit is used."] if used >= 0.75 else []
        ),
    )  # fmt: skip


@G.agent(
    "stress_testing",
    "Stress test",
    purpose="Shows what the open positions would lose in five kinds of crisis.",
    method="Applies round-number shocks to each market and adds up the results",
    needs=(Need.ACCOUNT,),
    evidence=EvidenceLabel.HYPOTHESIS,
    outputs={
        "scenarios": "Loss in each scenario and whether it stays within the drawdown limit",
        "worst": "The most harmful scenario",
        "worst_share": "Its loss as a share of the account",
    },
    limits=("The shocks are illustrations, not forecasts. Real crises differ.", _PAPER),
)
def stress_testing(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    held = _holdings(ctx)
    equity, _ = _equity(ctx)
    limit = ctx.account.limits().max_total_drawdown_pct
    view = analytics.stress(held, equity, loss_limit=limit)
    share = float(view["worst_loss_share"])
    name = str(view["worst"]).replace("_", " ")
    return AgentOutput(
        f"The worst of {len(view['scenarios'])} scenarios is '{name}', which would cost {percent(share)} of the "
        "account.",
        {"scenarios": view["scenarios"], "worst": view["worst"], "worst_share": share},
        warnings=[f"That is more than your limit of {percent(limit, 0)}."] if share > limit else [],
    )


@G.agent(
    "liquidity_risk",
    "Liquidity risk",
    purpose="Says how many days it would take to sell each position without dominating the market.",
    method="Position size divided by 10% of the average daily volume",
    needs=_BOOK,
    outputs={
        "positions": "Days needed for each position",
        "slowest_days": "The longest of them",
        "unknown": "Positions without volume data",
    },
    limits=("In a crisis volume can vanish just when everyone sells.", _PAPER),
)
def liquidity_risk(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    held = _holdings(ctx)
    found = ctx.group(sorted({h.symbol for h in held}), count=30, minimum=1, minimum_bars=10)
    volume = {n: float(s.volumes[-20:].mean()) for n, s in found.items() if s.has_volume and s.volumes[-20:].sum() > 0}
    view = analytics.exit_time(held, volume)
    slow = view["slowest_days"]
    if slow is None:
        text = "No position has volume data, so this risk is unknown."
    elif slow <= 1:
        text = "Every position could be sold within a day without being more than a tenth of usual volume."
    else:
        text = f"Selling every position at a tenth of usual volume would take {number(slow, 1)} trading days."
    return AgentOutput(
        text,
        {"positions": view["positions"], "slowest_days": slow, "unknown": view["volume_unknown"]},
        warnings=["At least one position needs more than a day to sell."] if slow is not None and slow > 1 else [],
    )


@G.agent(
    "concentration_risk",
    "Concentration",
    purpose="Warns when too much depends on one company or a handful of them.",
    method="Largest share, share of the top three, and the number of equal positions with the same concentration",
    needs=(Need.ACCOUNT,),
    outputs={
        "concentration": "Largest name, top three, and the Herfindahl index",
        "effective_names": "Number of equal positions that would be as concentrated",
        "over_limit": "Whether the largest name exceeds the limit for one instrument",
    },
    limits=("Different companies can still depend on the same thing.", _PAPER),
)
def concentration_risk(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    held = _holdings(ctx)
    equity, _ = _equity(ctx)
    view = analytics.concentration(held, equity)
    limit = ctx.account.limits().max_symbol_exposure_pct
    top = view["largest"]
    over = float(top["share_of_account"]) > limit
    return AgentOutput(
        f"{len({h.issuer for h in held})} names are as concentrated as {view['effective_names']:.1f} equal ones. "
        f"{top['name']} is the largest with {percent(float(top['share_of_account']), 0)} of the account.",
        {"concentration": view, "effective_names": view["effective_names"], "over_limit": over},
        warnings=[f"The largest name is above the limit of {percent(limit, 0)}."] if over else [],
    )


@G.agent(
    "correlation_risk",
    "Correlation risk",
    purpose="Checks whether the positions really spread risk or all fall together.",
    method="Correlations over two years and on the worst days only, and the share of one common factor",
    needs=_BOOK,
    outputs={
        "average": "Average correlation between positions",
        "on_bad_days": "The same on the worst tenth of days",
        "one_factor": "Share of all movement that one common factor explains",
        "highest_pairs": "Pairs that move most alike",
        "spreads_risk": "Whether the average stays below 0.5 on bad days too",
    },
    limits=("Needs at least two positions with shared trading days.", _PAPER),
)
def correlation_risk(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    held = _holdings(ctx)
    if len({h.symbol for h in held}) < 2:
        raise NotApplicable("Correlation needs at least two different positions.")
    returns = _returns(ctx, held)
    view = analytics.correlation_risk([h for h in held if h.symbol in returns], returns)
    average, bad = float(view["average_correlation"]), view["average_correlation_on_bad_days"]
    worst = max(average, float(bad)) if bad is not None else average
    return AgentOutput(
        f"The positions have an average correlation of {number(average)}"
        + (f", and {number(float(bad))} on bad days." if bad is not None else ".")
        + (" They spread risk." if worst < 0.5 else " They tend to fall together."),
        {
            "average": average, "on_bad_days": bad, "one_factor": view["share_of_movement_from_one_factor"],
            "highest_pairs": view["highest_pairs"], "spreads_risk": worst < 0.5,
        },
    )  # fmt: skip


@G.agent(
    "tail_risk",
    "Tail risk",
    purpose="Estimates losses that are rarer than anything seen in the sample.",
    method="Extreme value theory: a generalised Pareto fit to the worst 8% of days",
    needs=(Need.BARS,),
    minimum_bars=500,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "one_in_100": "Fall that is exceeded on one day in 100",
        "one_in_1000": "Fall that is exceeded on one day in 1,000",
        "normal_would_say": "One day in 1,000 according to a normal distribution",
        "heavy_tail": "Whether extreme days are clearly more common than in a normal distribution",
        "worst_seen": "Largest daily fall in the sample",
    },
    limits=("One in 1,000 days is an extrapolation from a few dozen bad days.",),
)
def tail_risk(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.daily(2000, minimum=500)
    r = log_returns(s)
    fit = tails.fit_extremes(r)
    hundred, thousand = -math.expm1(-fit.var(0.99)), -math.expm1(-fit.var(0.999))
    normal = -math.expm1(-tails.normal_var(r, 0.999))
    return AgentOutput(
        f"About one day in 1,000 falls more than {percent(thousand)}, where a normal distribution would say "
        f"{percent(normal)}. The worst day so far was {percent(-math.expm1(float(r.min())))}.",
        {
            "one_in_100": hundred, "one_in_1000": thousand, "normal_would_say": normal,
            "heavy_tail": fit.shape > 0.1 or thousand > 1.25 * normal, "worst_seen": -math.expm1(float(r.min())),
        },
    )  # fmt: skip


@G.agent(
    "risk_limit_enforcement",
    "Risk limit check",
    purpose="Shows how much of each limit is used and proves that the risk layer really refuses a reckless order.",
    method="Compares the account with every limit, then asks the risk layer about an order far too large",
    needs=(Need.ACCOUNT, Need.ORDER_PREVIEW, Need.BARS),
    minimum_bars=2,
    outputs={
        "limits": "Each limit, what is used, and the share",
        "exceeded": "Limits that are exceeded now",
        "reckless_order_refused": "Whether an order far larger than the account was refused; none when not tested",
        "refused_by": "Controls that refused it",
    },
    limits=("The test order is only checked, never placed.", _PAPER),
)
def risk_limit_enforcement(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    view, limits = ctx.account.portfolio(), ctx.account.limits()
    equity, _ = _equity(ctx)
    held = ctx.account.holdings()
    sizes: dict[str, float] = {}
    for h in held:
        sizes[h.issuer] = sizes.get(h.issuer, 0.0) + abs(h.value) / equity
    daily = max(0.0, -float(view["daily_pnl"] or 0.0)) / max(1e-9, float(view.get("day_start_equity") or equity))
    used = {
        "open_risk": (float(view["open_risk"]) / equity, limits.max_open_risk_pct),
        "daily_loss": (daily, limits.max_daily_loss_pct),
        "drawdown": (float(view["drawdown_pct"] or 0.0) / 100, limits.max_total_drawdown_pct),
        "one_instrument": (max(sizes.values(), default=0.0), limits.max_symbol_exposure_pct),
        "open_positions": (float(view["open_positions_count"]), float(limits.max_open_positions)),
    }
    rows = [{"limit": k, "used": a, "allowed": b, "share": a / b} for k, (a, b) in used.items()]
    price = float(ctx.daily(5, minimum=2).closes[-1])
    item = ctx.instrument
    rate = ctx.account.rate(item.quote_currency)
    unit = price * rate * item.contract_size
    # A thousand times the account, or as much as one order may hold, which is less for a coin worth a few rupees.
    huge = portfolio.round_down(min(1000 * equity / unit, MAX_ORDER_QUANTITY), item.lot_step)
    times = huge * unit / equity
    refused, refused_by, tested = None, [], "No order can be large enough to test the risk layer with this instrument."
    if times >= 5:
        answer = ctx.preview_order(
            {
                "instrument": item.symbol,
                "side": "buy",
                "quantity_lots": huge,
                "stop_loss": item.round_price(price * 0.9),
            }
        )["decision"]
        refused, refused_by = not answer["approved"], [c["control"] for c in answer["checks"] if not c["passed"]]
        tested = (
            f"A test order of {times:,.0f} times the account was {'refused, as it must be' if refused else 'accepted'}."
        )
    exceeded = [str(r["limit"]) for r in rows if float(str(r["share"])) > 1]
    top = max(rows, key=lambda r: float(str(r["share"])))
    warnings = ["The risk layer accepted a reckless order. Stop trading and report this."] if refused is False else []
    if exceeded:
        warnings.append(f"Exceeded: {', '.join(e.replace('_', ' ') for e in exceeded)}.")
    most = float(str(top["share"]))
    return AgentOutput(
        (
            f"The most used limit is {str(top['limit']).replace('_', ' ')} ({percent(most, 0)}). "
            if most > 0
            else "None of your limits is used at the moment. "
        )
        + tested,
        {
            "limits": rows, "exceeded": exceeded, "reckless_order_refused": refused, "refused_by": refused_by,
        },
        warnings=warnings,
    )  # fmt: skip


@G.agent(
    "circuit_breaker_monitoring",
    "Safety stops",
    purpose="Reports every stop that can halt trading: yours, the application's, and the exchange's.",
    method="Emergency stop, daily loss against its limit, paused data sources, and the index fall against 10%",
    needs=(Need.ACCOUNT, Need.SYSTEM, Need.GROUP),
    outputs={
        "emergency_stop": "Whether you switched trading off",
        "daily_loss_used": "Share of the daily loss limit that is used",
        "paused_sources": "Data sources that are paused after repeated errors",
        "index_move": "Last daily move of the Nifty 50, when it has prices",
        "halt_near": "Whether the index is close to the 10% fall that halts Indian markets",
        "trading_possible": "Whether any of your own stops blocks new orders",
    },
    limits=("Exchange halts are judged from daily closes, not live.", _PAPER),
)
def circuit_breaker_monitoring(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    view, limits = ctx.account.portfolio(), ctx.account.limits()
    start = float(view.get("day_start_equity") or view["equity"] or 1.0)
    loss = max(0.0, -float(view["daily_pnl"] or 0.0)) / start
    used = loss / limits.max_daily_loss_pct
    paused = [p["title"] for p in ctx.system("providers") if p["status"] == "paused"]
    index = ctx.group(["NIFTY50"], count=5, minimum=0, minimum_bars=2).get("NIFTY50")
    fall = float(index.closes[-1] / index.closes[-2] - 1) if index is not None else None
    near = fall is not None and fall <= -0.07
    blocked = bool(view["emergency_stop"]) or used >= 1
    reasons = []
    if view["emergency_stop"]:
        reasons.append("your emergency stop is on")
    if used >= 1:
        reasons.append("the daily loss limit is reached")
    return AgentOutput(
        f"New orders are blocked because {' and '.join(reasons)}."
        if blocked
        else f"No stop is active. {percent(used, 0)} of the daily loss limit is used.",
        {
            "emergency_stop": bool(view["emergency_stop"]), "daily_loss_used": used, "paused_sources": paused,
            "index_move": fall, "halt_near": near, "trading_possible": not blocked,
        },
        warnings=[f"Paused data sources: {', '.join(paused)}."] if paused else [],
    )  # fmt: skip
