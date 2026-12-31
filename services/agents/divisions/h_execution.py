"""Division H: planning and checking orders. None of these agents can place, change, or cancel one."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any, Literal

import numpy as np
from pydantic import Field

from core.contracts.vocabulary import DataClass, EvidenceLabel, Timeframe
from core.exceptions import InsufficientDataError
from services.agents.framework import AgentContext, AgentOutput, AgentParams, Division, Need, NeedsInput, NotApplicable
from services.agents.tools import counted, last, log_returns, percent
from services.markets.compliance import assess, live_routes
from services.quantitative.indicators import atr
from services.quantitative.microstructure import square_root_impact
from services.quantitative.statistics import newey_west_variance
from services.quantitative.volume import session_ids

H = Division("H")
_PLAN = "This is a plan. Nothing is sent, and the paper account has no automatic slicing."


class OrderParams(AgentParams):
    side: Literal["buy", "sell"] = Field(default="buy", description="buy or sell")
    quantity: float | None = Field(default=None, gt=0, le=1e12, description="Quantity; empty for the smallest one")


class CheckedOrder(OrderParams):
    order_type: Literal["market", "limit", "stop"] = Field(default="market", description="Order type")
    limit_price: float | None = Field(default=None, gt=0, description="Price of a limit order")
    stop_price: float | None = Field(default=None, gt=0, description="Price that starts a stop order")
    stop_loss: float | None = Field(default=None, gt=0, description="Price at which the position is closed at a loss")
    take_profit: float | None = Field(default=None, gt=0, description="Price at which it is closed at a profit")


def _quantity(ctx: AgentContext, params: OrderParams) -> float:
    item = ctx.instrument
    quantity = params.quantity or max(item.min_quantity, item.lot_step)
    problems = item.quantity_errors(quantity)
    if problems:
        raise NeedsInput(problems[0])
    return quantity


@H.agent(
    "order_validation",
    "Order check",
    purpose="Asks the risk layer whether an order would be allowed, and explains each reason against it.",
    method="Runs all controls of the independent risk layer on the order without placing it",
    needs=(Need.BARS, Need.ORDER_PREVIEW),
    params=CheckedOrder,
    minimum_bars=20,
    outputs={
        "allowed": "Whether the risk layer would accept it",
        "problems": "Every reason against it",
        "controls_passed": "Number of controls that passed",
        "controls_total": "Number of controls",
        "expected_price": "Expected fill price",
        "charges": "Expected charges in the account's currency",
        "order": "The order that was checked",
    },
    limits=("The answer holds for this moment. The order is checked again when you place it.",),
)
def order_validation(ctx: AgentContext, params: CheckedOrder) -> AgentOutput:
    item, sign = ctx.instrument, 1 if params.side == "buy" else -1
    order: dict[str, Any] = {
        "instrument": item.symbol, "side": params.side, "quantity_lots": _quantity(ctx, params),
        "order_type": params.order_type, "limit_price": params.limit_price, "stop_price": params.stop_price,
        "stop_loss": params.stop_loss, "take_profit": params.take_profit,
    }  # fmt: skip
    if params.stop_loss is None:
        s = ctx.daily(60, minimum=20)
        order["stop_loss"] = item.round_price(float(s.closes[-1]) - sign * 2 * last(atr(s.highs, s.lows, s.closes)))
        ctx.warn("You gave no stop, so one at two average daily ranges was assumed.")
    answer = ctx.preview_order({k: v for k, v in order.items() if v is not None})
    decision = answer["decision"]
    passed = sum(bool(c["passed"]) for c in decision["checks"])
    waits = params.order_type == "market" and answer.get("would_fill_now") is False
    what = f"this order to {params.side} {item.sized(float(order['quantity_lots']))}"
    accepted = f"The risk layer would accept {what}." + (
        " It would then wait, because there is no live price to fill it at now." if waits else ""
    )
    return AgentOutput(
        accepted
        if decision["approved"]
        else f"The risk layer would refuse {what}: {' '.join(decision['reasons'][:3])}",
        {
            "allowed": decision["approved"], "problems": decision["reasons"], "controls_passed": passed,
            "controls_total": len(decision["checks"]), "expected_price": answer.get("estimated_fill_price"),
            "charges": answer.get("estimated_cost_in_account"), "order": order,
        },
    )  # fmt: skip


@H.agent(
    "order_routing",
    "Order routing",
    purpose="Says where an order for this instrument may go, and what still blocks real money.",
    method="Checks the instrument's support state, the rules of your country, and the eight conditions for real orders",
    needs=(Need.SYSTEM,),
    outputs={
        "route": "paper account, or none",
        "reasons": "Why",
        "rules": "Assessment for your country with its sources",
        "broker_accounts": "Connected broker accounts, their mode, and whether their records agree",
        "real_money_routes": "Whether the loaded rules allow real-money orders for this instrument, broker by broker",
        "real_money": "Whether a real-money order could be prepared now. The owner still has to confirm each one.",
    },
    limits=("The assessment of rules is a summary of public sources, not legal advice.",),
)
def order_routing(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    item = ctx.instrument
    settings, live, broker = ctx.system("settings"), ctx.system("live"), ctx.system("broker")
    rules = assess(item, settings["jurisdiction"])
    paper = rules.get("support", item.support.value) == "paper_trading"
    reasons = [f"{item.name} is {str(rules.get('support', item.support.value)).replace('_', ' ')} here."]
    reasons += [str(g["detail"]) for g in live["gates"] if not g["passed"]][:2]
    routes = live_routes(item, settings["jurisdiction"])
    open_now = bool(live["ready"]) and any(r["permitted"] for r in routes)
    met = f"{sum(bool(g['passed']) for g in live['gates'])} of {len(live['gates'])} conditions are met"
    return AgentOutput(
        f"Orders for {item.symbol} {'go to the paper account' if paper else 'are not accepted'}. "
        + (f"Real money is open: {met}." if open_now else f"Real money is locked: {met}."),
        {
            "route": "paper" if paper else None, "reasons": reasons, "rules": rules, "broker_accounts": broker,
            "real_money_routes": routes, "real_money": open_now,
        },
    )  # fmt: skip


class PlanParams(OrderParams):
    urgency: Literal["low", "normal", "high"] = Field(default="normal", description="How fast it must be done")


@H.agent(
    "execution_planning",
    "Execution planning",
    purpose="Chooses how an order should be worked: at once, with a limit, or spread over the day.",
    method="Weighs the order's share of daily volume, the spread, and the expected impact against the urgency",
    needs=(Need.BARS, Need.QUOTE),
    params=PlanParams,
    minimum_bars=30,
    outputs={
        "style": "market order, limit order, spread over time, or split over days",
        "why": "Reason for the choice",
        "share_of_day": "The order as a share of an average day's volume",
        "expected_cost": "Expected cost of doing it at once, as a fraction of the price",
        "days": "Days needed at 5% of daily volume",
    },
    limits=(_PLAN,),
)
def execution_planning(ctx: AgentContext, params: PlanParams) -> AgentOutput:
    quantity, quote = _quantity(ctx, params), ctx.quote()
    s = ctx.daily(60, minimum=30)
    volume = float(s.volumes[-20:].mean()) if s.has_volume else 0.0
    spread = quote.spread / quote.mid
    share = quantity / volume if volume > 0 else None
    impact = square_root_impact(quantity, volume, float(log_returns(s).std(ddof=1))) if volume > 0 else 0.0
    cost = spread / 2 + impact
    days = math.ceil(share / 0.05) if share is not None else None
    if share is not None and share > 0.05:
        style, why = "split_over_days", "the order is more than 5% of a usual day, which the risk layer refuses at once"
    elif share is not None and share > 0.005 and params.urgency != "high":
        style, why = "spread_over_time", "it is large enough to move the price if sent at once"
    elif params.urgency == "high":
        style, why = "market", "speed matters more than the spread"
    elif spread > 0.0005 or params.urgency == "low":
        style, why = "limit", "waiting for your price saves the spread"
    else:
        style, why = "market", "the order is small and the spread is narrow"
    text = (
        f"Best way for {ctx.instrument.sized(quantity)}: {style.replace('_', ' ')}, because {why}. "
        f"Doing it at once would cost about {percent(cost, 3)}."
    )
    if quote.data_class is DataClass.END_OF_DAY:
        text += " There is no live price, so the order would fill on the next trading day."
    return AgentOutput(
        text,
        {"style": style, "why": why, "share_of_day": share, "expected_cost": cost, "days": days},
    )


class SliceParams(OrderParams):
    quantity: float | None = Field(
        default=None, gt=0, le=1e12, description="Quantity; empty for a hundred times the smallest one"
    )
    slices: int = Field(default=6, ge=2, le=50, description="Number of parts")


def _whole_order(ctx: AgentContext, params: SliceParams) -> float:
    """The smallest quantity cannot be split, so the example without a quantity is a larger one."""
    if params.quantity is None:
        smallest = max(ctx.instrument.min_quantity, ctx.instrument.lot_step)
        params = params.model_copy(update={"quantity": round(100 * smallest, 10)})
    return _quantity(ctx, params)


def _split(ctx: AgentContext, quantity: float, weights: np.ndarray) -> list[float]:
    """Whole lots that follow the weights and add up exactly to the quantity."""
    step = ctx.instrument.lot_step
    edges = np.concatenate([[0.0], np.cumsum(weights / weights.sum())]) * quantity
    marks = [round(float(e) / step) * step for e in edges]
    marks[-1] = quantity
    return [float(f"{b - a:.12g}") for a, b in zip(marks[:-1], marks[1:], strict=True)]


def _today(ctx: AgentContext) -> tuple[datetime, datetime]:
    """The rest of this session, or the whole next one."""
    calendar = ctx.instrument.calendar
    session = calendar.current_session(ctx.now)
    if session is not None and (session.close - ctx.now) > timedelta(minutes=30):
        return ctx.now, session.close
    start = calendar.next_open(ctx.now)
    following = calendar.current_session(start + timedelta(seconds=1)) if start is not None else None
    if following is None:
        raise NotApplicable("The next trading session is not known.")
    ctx.warn("The market is closed or closing soon, so the plan is for the next session.")
    return following.open, following.close


@H.agent(
    "vwap_execution",
    "VWAP plan",
    purpose="Splits an order so that each part follows the usual volume of its time of day.",
    method="Average share of volume in each 15 minutes over past sessions; the parts add up to the order exactly",
    needs=(Need.BARS,),
    params=SliceParams,
    minimum_bars=80,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "schedule": "Start time and quantity of each part",
        "largest_part": "Share of the order in the largest part",
        "sessions_used": "Past sessions behind the volume curve",
    },
    limits=("The volume of today can differ a lot from the average.", _PLAN),
)
def vwap_execution(ctx: AgentContext, params: SliceParams) -> AgentOutput:
    quantity = _whole_order(ctx, params)
    s = ctx.bars(1000, Timeframe.M15, minimum=80)
    if not s.has_volume or s.volumes.sum() <= 0:
        raise NotApplicable("A VWAP plan needs volume, and this source has none for the instrument.")
    start, end = _today(ctx)
    zone = ctx.instrument.calendar.tz
    usual: dict[int, list[float]] = {}
    for bar in s.candles:
        local = bar.timestamp.astimezone(zone)
        usual.setdefault(local.hour * 60 + local.minute, []).append(bar.volume)
    span = (end - start) / params.slices
    times = [start + i * span for i in range(params.slices)]
    weights = []
    for begin in times:
        first = begin.astimezone(zone).hour * 60 + begin.astimezone(zone).minute
        inside = [v for m, v in usual.items() if first - 15 < m < first + span.total_seconds() / 60]
        weights.append(sum(float(np.mean(v)) for v in inside) or 1e-9)
    parts = _split(ctx, quantity, np.array(weights))
    schedule = [{"start": t, "quantity": q} for t, q in zip(times, parts, strict=True) if q > 0]
    share = max(parts) / quantity
    return AgentOutput(
        "The order is too small to split, so it goes in one piece."
        if len(schedule) == 1
        else f"{counted(len(schedule), 'part')} between {start.astimezone(zone):%H:%M} and "
        f"{end.astimezone(zone):%H:%M %Z}; the largest is {percent(share, 0)} of the order, when most volume usually "
        "trades.",
        {
            "schedule": schedule, "largest_part": share,
            "sessions_used": len(set(session_ids(s, ctx.instrument.calendar).tolist())),
        },
    )  # fmt: skip


class TimeParams(SliceParams):
    minutes: int = Field(default=60, ge=10, le=600, description="Minutes over which to spread the order")


@H.agent(
    "twap_execution",
    "TWAP plan",
    purpose="Splits an order into equal parts over a period, at slightly irregular times.",
    method="Equal whole lots; each time is moved by up to a fifth of the gap so that the pattern is not obvious",
    needs=(),
    params=TimeParams,
    outputs={
        "schedule": "Time and quantity of each part",
        "every_minutes": "Average gap between the parts",
        "ends_in_session": "Whether the plan fits into the session",
    },
    limits=("Ignores how volume changes during the day.", _PLAN),
)
def twap_execution(ctx: AgentContext, params: TimeParams) -> AgentOutput:
    quantity = _whole_order(ctx, params)
    start, end = _today(ctx)
    gap = params.minutes * 60 / params.slices
    # The same order always gets the same plan, so that it can be checked again.
    shift = np.random.default_rng(int(quantity * 1000) % 2**32 + params.slices).uniform(-0.2, 0.2, params.slices)
    shift[0] = max(0.0, float(shift[0]))
    times = [start + timedelta(seconds=round((i + float(shift[i])) * gap)) for i in range(params.slices)]
    parts = _split(ctx, quantity, np.ones(params.slices))
    fits = start + timedelta(minutes=params.minutes) <= end
    schedule = [{"time": t, "quantity": q} for t, q in zip(times, parts, strict=True) if q > 0]
    return AgentOutput(
        "The order is too small to split, so it goes in one piece."
        if len(schedule) == 1
        else f"{counted(len(schedule), 'nearly equal part')}, about every {gap / 60:.0f} minutes"
        + (", inside the session." if fits else ". The period is longer than the rest of the session."),
        {"schedule": schedule, "every_minutes": gap / 60, "ends_in_session": fits},
        warnings=[] if fits else ["Shorten the period or start at the next open."],
    )


class LimitParams(OrderParams):
    days: int = Field(default=3, ge=1, le=20, description="Days you are willing to wait")


@H.agent(
    "limit_order_logic",
    "Limit price",
    purpose="Suggests a limit price by weighing the saving against the chance of missing the trade.",
    method="For several distances: how often past prices reached them in time, and what missing out cost, with the "
    "past trend taken out. A price is suggested only when its gain is too large for luck",
    needs=(Need.BARS,),
    params=LimitParams,
    minimum_bars=150,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "choices": "Each distance: price, chance of a fill, average result against trading at once, and its error",
        "suggested_price": "Price that was clearly better than trading at once, or empty",
        "chance_of_fill": "How often it was reached in time",
        "gain": "Its average gain against trading at once, as a fraction",
    },
    limits=("Touching a price does not guarantee a fill.", "Based on daily highs and lows."),
)
def limit_order_logic(ctx: AgentContext, params: LimitParams) -> AgentOutput:
    s = ctx.daily(500, minimum=150)
    sign = 1 if params.side == "buy" else -1
    n, price = params.days, float(s.closes[-1])
    unit = last(atr(s.highs, s.lows, s.closes)) / price
    # Without the past trend: after a year of falling prices every wait looks clever to a buyer. A day opens before its
    # own part of the trend, and nobody knows when it made its low, so the cautious value is used there.
    flat = np.exp(-float(log_returns(s).mean()) * np.arange(len(s)))
    early = np.concatenate([flat[:1], flat[:-1]])
    edge = s.lows * np.maximum(flat, early) if sign > 0 else s.highs * np.minimum(flat, early)
    ahead = np.arange(len(s) - n)[:, None] + np.arange(1, n + 1)
    now = (s.closes * flat)[: len(s) - n, None]
    edges, opens = (sign * (1 - v[ahead] / now) for v in (edge, s.opens * early))
    later = sign * (1 - (s.closes * flat)[ahead[:, -1]] / now[:, 0])
    rows = []
    for steps in (0.25, 0.5, 1.0, 1.5):
        away = steps * unit
        reached = edges >= away
        first = reached.argmax(axis=1)
        # A fill saves the distance, or more when a day opens beyond it. A miss means trading when the wait is over.
        saved = np.maximum(away, opens[np.arange(len(opens)), first])
        result = np.where(reached.any(axis=1), saved, later)
        rows.append(
            {
                "ranges_away": steps, "price": ctx.instrument.round_price(price * (1 - sign * away)),
                "chance_of_fill": float(reached.any(axis=1).mean()), "gain": float(result.mean()),
                "error": math.sqrt(newey_west_variance(result, n - 1) / len(result)),
            }
        )  # fmt: skip
    # Four distances are tried, so the best one must stand out more than a single one would.
    best = max((r for r in rows if r["gain"] > 2.5 * r["error"] > 0), key=lambda r: r["gain"], default=None)
    near = rows[1]
    return AgentOutput(
        f"A limit at {ctx.price(best['price'])} was reached within {counted(n, 'day')} in "
        f"{percent(best['chance_of_fill'], 0)} of past cases and was {percent(best['gain'], 2)} better on average than "
        "trading at once."
        if best
        else f"No limit price was clearly better than trading at once. A limit at {ctx.price(near['price'])}, for "
        f"example, was reached within {counted(n, 'day')} in {percent(near['chance_of_fill'], 0)} of past cases, and "
        "the other times the price had moved away.",
        {
            "choices": rows, "suggested_price": best["price"] if best else None,
            "chance_of_fill": best["chance_of_fill"] if best else None, "gain": best["gain"] if best else None,
        },
    )  # fmt: skip


@H.agent(
    "market_order_safeguards",
    "Market order safeguards",
    purpose="Checks whether a market order is safe right now, and gives the worst price to accept.",
    method="Age of the price, session, spread against its usual size, and the move since the last close",
    needs=(Need.BARS, Need.QUOTE),
    params=OrderParams,
    minimum_bars=30,
    outputs={
        "safe": "Whether all checks passed",
        "problems": "Checks that failed",
        "worst_price": "Price beyond which the order should be canceled",
        "spread": "Present spread as a fraction of the price",
        "move_in_deviations": "Move since the last close in usual daily moves",
    },
    limits=("Conditions can change in the second after the check.",),
)
def market_order_safeguards(ctx: AgentContext, params: OrderParams) -> AgentOutput:
    quote = ctx.quote()
    s = ctx.daily(120, minimum=30)
    usual = float(log_returns(s)[-60:].std(ddof=1))
    spread, move = quote.spread / quote.mid, math.log(quote.mid / float(s.closes[-1]))
    size = move / usual if usual > 0 else 0.0
    normal = ctx.instrument.typical_spread / quote.mid
    problems = []
    if quote.data_class is DataClass.END_OF_DAY:
        problems.append("There is no live price: this source gives one price a day, so the order would wait.")
    if quote.is_stale:
        problems.append("The price is too old.")
    if quote.session_open is False:
        problems.append("The market is closed.")
    if not quote.data_class.is_real:
        problems.append("The price is simulated.")
    if spread > max(0.005, 5 * normal):
        problems.append(f"The spread is unusually wide ({percent(spread, 2)}).")
    if abs(size) > 4:
        problems.append(f"The price jumped {abs(size):.1f} usual daily moves since the last close.")
    sign = 1 if params.side == "buy" else -1
    edge = quote.ask if sign > 0 else quote.bid
    worst = ctx.instrument.round_price(edge * (1 + sign * max(0.002, 0.25 * usual)))
    return AgentOutput(
        f"A market order looks safe. Do not accept a price {'above' if sign > 0 else 'below'} {ctx.price(worst)}."
        if not problems
        else f"Do not use a market order now. {' '.join(problems)}",
        {
            "safe": not problems, "problems": problems, "worst_price": worst, "spread": spread,
            "move_in_deviations": size,
        },
    )  # fmt: skip


@H.agent(
    "slippage_monitoring",
    "Slippage monitoring",
    purpose="Watches whether fills are getting worse over time.",
    method="Slippage of every paper fill against its reference price; the newest twenty against the ones before",
    needs=(Need.ACCOUNT,),
    outputs={
        "fills": "Number of fills",
        "average": "Average slippage as a fraction of the price",
        "recent": "Average of the newest twenty",
        "worsening": "Whether the newest ones are clearly worse",
        "by_instrument": "Average for each instrument",
    },
    limits=("Paper slippage comes from a model, so it changes with spread, size, and volatility only.",),
)
def slippage_monitoring(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    rows = [f for f in ctx.account.fills() if f["reference_price"]]
    if not rows:
        raise InsufficientDataError("There are no fills yet.")
    rows.sort(key=lambda f: str(f["created_at"]))

    def slip(f: dict[str, Any]) -> float:
        sign = 1 if str(f["side"]).upper() == "BUY" else -1
        return sign * (float(f["fill_price"]) / float(f["reference_price"]) - 1)

    values = np.array([slip(f) for f in rows])
    recent, before = values[-20:], values[:-20]
    worse = False
    if len(before) >= 20:
        error = math.sqrt(recent.var(ddof=1) / len(recent) + before.var(ddof=1) / len(before))
        worse = bool(recent.mean() - before.mean() > 2 * error)
    names = sorted({str(f["instrument"]) for f in rows})
    return AgentOutput(
        f"{counted(len(rows), 'fill')} slipped {percent(float(values.mean()), 3)} on average"
        + (", and the newest ones are clearly worse." if worse else "."),
        {
            "fills": len(rows), "average": float(values.mean()), "recent": float(recent.mean()), "worsening": worse,
            "by_instrument": {
                n: float(np.mean([v for v, f in zip(values, rows, strict=True) if f["instrument"] == n])) for n in names
            },
        },
    )  # fmt: skip


@H.agent(
    "fill_quality_analysis",
    "Fill quality",
    purpose="Places each fill within that day's price range, to see whether you usually buy high or low.",
    method="Position of the fill between the day's low and high, turned around for sales",
    needs=(Need.ACCOUNT, Need.GROUP),
    outputs={
        "fills": "Number of fills with a known day range",
        "average_place": "0 is the best price of the day, 1 the worst",
        "worst": "The five worst fills",
        "outside_range": "Fills outside the day's range, which would point to a data problem",
    },
    limits=("The day's range is known only afterwards, so the best price could not have been aimed at.",),
)
def fill_quality_analysis(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    fills = ctx.account.fills()
    if not fills:
        raise InsufficientDataError("There are no fills yet.")
    days = ctx.group(sorted({str(f["instrument"]) for f in fills}), count=250, minimum=1, minimum_bars=1)
    ranges = {(n, c.timestamp.date().isoformat()): (c.low, c.high) for n, s in days.items() for c in s.candles}
    rows: list[dict[str, Any]] = []
    outside: list[dict[str, Any]] = []
    for f in fills:
        found = ranges.get((str(f["instrument"]), str(f["created_at"])[:10]))
        if found is None or found[1] <= found[0]:
            continue
        low, high = found
        place = (float(f["fill_price"]) - low) / (high - low)
        entry = {
            "instrument": f["instrument"], "side": f["side"], "price": f["fill_price"], "time": f["created_at"],
            "place": place if str(f["side"]).upper() == "BUY" else 1 - place,
        }  # fmt: skip
        slack = 0.001 * high
        (rows if low - slack <= float(f["fill_price"]) <= high + slack else outside).append(entry)
    if not rows and not outside:
        raise InsufficientDataError("The days of these fills are not complete yet.")
    average = float(np.mean([r["place"] for r in rows])) if rows else None
    return AgentOutput(
        f"On average the fills were {percent(average, 0)} of the way from the day's best to its worst price."
        + (f" Fills outside the day's range: {len(outside)}." if outside else ""),
        {
            "fills": len(rows), "average_place": average, "worst": sorted(rows, key=lambda r: -r["place"])[:5],
            "outside_range": outside,
        },
        warnings=["Fills outside the day's range point to a data problem."] if outside else [],
    )  # fmt: skip


@H.agent(
    "duplicate_order_prevention",
    "Duplicate orders",
    purpose="Looks for orders that were probably sent twice by mistake.",
    method="Same instrument, side, and quantity within five minutes; the risk layer itself blocks exact repeats",
    needs=(Need.ACCOUNT,),
    params=OrderParams,
    outputs={
        "suspects": "Pairs of orders that look like repeats",
        "blocked": "Orders that the risk layer refused as repeats",
        "window_seconds": "Time in which the risk layer refuses a repeat",
        "checked": "Number of orders checked",
    },
    limits=("Two equal orders can be intended.",),
)
def duplicate_order_prevention(ctx: AgentContext, params: OrderParams) -> AgentOutput:
    orders = sorted(ctx.account.orders(), key=lambda o: str(o["created_at"]))
    suspects, blocked = [], 0
    accepted: dict[tuple[str, str, float], dict[str, Any]] = {}
    for order in orders:
        if order["status"] == "REJECTED":
            blocked += "duplicate" in str(order["rejection_reason"] or "").lower()
            continue
        key = (str(order["instrument"]), str(order["side"]), float(order["initial_quantity"] or order["quantity_lots"]))
        earlier = accepted.get(key)
        if earlier is not None:
            gap = datetime.fromisoformat(order["created_at"]) - datetime.fromisoformat(earlier["created_at"])
            if gap <= timedelta(minutes=5):
                suspects.append(
                    {
                        "first": earlier["order_id"], "second": order["order_id"], "instrument": key[0],
                        "seconds_apart": gap.total_seconds(),
                    }
                )  # fmt: skip
        accepted[key] = order
    return AgentOutput(
        f"Likely repeats: {len(suspects)} among {counted(len(orders), 'order')}. The risk layer refused {blocked}."
        if suspects or blocked
        else f"No repeat among {counted(len(orders), 'order')}.",
        {
            "suspects": suspects, "blocked": blocked, "checked": len(orders),
            "window_seconds": ctx.account.limits().duplicate_window_seconds,
        },
    )  # fmt: skip


@H.agent(
    "broker_reconciliation",
    "Reconciliation",
    purpose="Proves that the account's balance, ledger, and fills tell the same story.",
    method="Adds up the whole ledger again and compares it with the balance; compares every order with its fills",
    needs=(Need.ACCOUNT, Need.SYSTEM),
    outputs={
        "agrees": "Whether everything matches",
        "differences": "What does not match",
        "ledger_total": "Balance recomputed from the ledger entries",
        "balance": "Balance shown by the account",
        "broker_accounts": "Connected broker accounts, their mode, and whether their records agree",
    },
    limits=("Without a connected broker there is only one set of books to check.",),
)
def broker_reconciliation(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    view, found = ctx.account.portfolio(), ctx.account.discrepancies()
    entries = ctx.account.ledger()
    newest = max((int(r["epoch"]) for r in entries), default=0)
    amounts = [float(r["amount"]) for r in entries if int(r["epoch"]) == newest]
    # Only complete books can be added up: the first entry must be the opening balance.
    complete = bool(entries) and any(r["kind"] == "opening_balance" and int(r["epoch"]) == newest for r in entries)
    total = math.fsum(amounts) if complete else None
    balance = float(view["balance"])
    problems = list(found["discrepancies"])
    if total is not None and abs(total - balance) > 0.005 * max(1, len(amounts)) ** 0.5 + 0.01:
        problems.append(f"The ledger adds up to {total:,.2f}, but the balance is {balance:,.2f}.")
    broker = ctx.system("broker")
    unclear = [a for a in broker["accounts"] if a["status"] == "connected" and not a["reconciled"]]
    if unclear:
        problems.append(f"{counted(len(unclear), 'broker account')} not in agreement with the broker's record.")
    return AgentOutput(
        f"The books agree. Checked: {counted(found['orders_checked'], 'order')} and "
        f"{counted(len(entries), 'ledger entry', 'ledger entries')}."
        if not problems
        else f"The books do not agree. {problems[0]}",
        {
            "agrees": not problems, "differences": problems, "ledger_total": total, "balance": balance,
            "broker_accounts": broker,
        },
        warnings=["Stop trading in this account until the difference is explained."] if problems else [],
    )  # fmt: skip
