"""Division D: how trades happen. Real order books and trades are never replaced by estimates from bars.

Agents that need an order book or single trades answer "no data" when no connected source has them. Agents that
estimate the same thing from bars say so in their evidence label and in their limits.
"""

from __future__ import annotations

import math
from typing import Literal

import numpy as np
from pydantic import Field

from core.contracts.schemas import OrderSide
from core.contracts.vocabulary import EvidenceLabel, Timeframe
from core.exceptions import InsufficientDataError, JarvisError
from core.money import plain
from services.agents.framework import AgentContext, AgentOutput, AgentParams, Division, Need, NotApplicable
from services.agents.tools import counted, has_range, log_returns, number, percent, squash
from services.execution.costs import assumed_spread
from services.execution.fills import estimate_slippage
from services.quantitative import microstructure as micro
from services.quantitative import portfolio, volume
from services.quantitative.structure import liquidity_sweeps

D = Division("D")


@D.agent(
    "order_book",
    "Order book",
    purpose="Reads the real queue of buyers and sellers: spread, depth, and which side is heavier.",
    method="Totals of the best ten levels on each side and the price weighted by their sizes",
    needs=(Need.ORDER_BOOK,),
    evidence=EvidenceLabel.VERIFIED_FACT,
    outputs={
        "book": "Spread, depth, value, and imbalance of the best levels",
        "walls": "Up to five levels a side that hold at least four times the average of the others, largest first",
    },
    limits=(
        "Orders can be cancelled at any moment.",
        "Exists only where a source publishes its book, such as Binance.",
    ),
)
def order_book(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    book = ctx.order_books()[-1]
    view = micro.book_summary(book)
    walls = []
    for side, levels in (("buyers", book.bids), ("sellers", book.asks)):
        total = sum(q for _, q in levels)
        # Against the average and not the median: most levels of a real book are tiny, and half would look like walls.
        large = [(p, q) for p, q in levels if q >= 4 * (total - q) / max(1, len(levels) - 1) > 0]
        walls += [{"side": side, "price": p, "quantity": q} for p, q in sorted(large, key=lambda x: -x[1])[:5]]
    lean = float(view["imbalance"])
    return AgentOutput(
        f"The spread is {percent(view['spread_bps'] / 10_000, 3)} of the price, and "
        + (
            f"{'buyers' if lean > 0 else 'sellers'} hold {percent((1 + abs(lean)) / 2, 0)} of the size near it."
            if abs(lean) >= 0.01
            else "buyers and sellers hold the same size near it."
        ),
        {"book": view, "walls": walls},
        stance=squash(lean, 0.5),
        confidence=0.15,
    )


@D.agent(
    "liquidity",
    "Liquidity",
    purpose="Says how much can be traded without moving the price much, and whether that is getting harder.",
    method="Average daily traded value, the Amihud measure of price impact, and both against the past",
    minimum_bars=60,
    outputs={
        "daily_value": "Average value traded per day over 20 days, in the quote currency",
        "impact_per_million": "Usual price move for each million traded",
        "against_past": "Present impact measure divided by its earlier level; above 1 is less liquid",
        "one_percent_of_day": "Value that would be 1% of a day's trading",
    },
    limits=("Based on daily bars. It says nothing about single moments of the day.",),
)
def liquidity(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.daily(260, minimum=60)
    if not s.has_volume or s.volumes[-20:].sum() <= 0:
        raise NotApplicable("This source has no volume for the instrument.")
    value = float(np.mean(s.closes[-20:] * s.volumes[-20:]))
    now, before = micro.amihud_illiquidity(s.tail(21)), micro.amihud_illiquidity(s.head(len(s) - 21))
    against = now / before if before > 0 else None
    text = f"About {value:,.0f} {ctx.instrument.quote_currency} change hands per day."
    if against is not None:
        text += (
            " It has become harder to trade than before." if against > 1.5
            else " It is easier to trade than before." if against < 0.67 else " That is about as liquid as before."
        )  # fmt: skip
    return AgentOutput(
        text,
        {
            "daily_value": value, "impact_per_million": now * 1e6, "against_past": against,
            "one_percent_of_day": value * 0.01,
        },
    )  # fmt: skip


@D.agent(
    "order_flow_imbalance",
    "Order-flow imbalance",
    purpose="Measures whether orders are being added on the buying or the selling side right now.",
    method="Compares several real order books taken one after another (Cont, Kukanov and Stoikov)",
    needs=(Need.ORDER_BOOK,),
    outputs={
        "imbalance": "Sum of the changes at the best prices; positive is buying pressure",
        "relative": "The same as a share of the usual size at the best prices",
        "samples": "Number of order books compared",
        "seconds": "Time between the first and the last",
    },
    limits=("Covers a few seconds only.", "Needs a source with a live order book."),
    timeout=30,
)
def order_flow_imbalance(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    books = ctx.order_books(samples=6)
    if len(books) < 2:
        raise InsufficientDataError("The source sent only one order book, and a change needs two.")
    flow = volume.order_flow_imbalance(books)
    usual = float(np.mean([b.bids[0][1] + b.asks[0][1] for b in books])) / 2
    total = float(np.sum(flow))
    relative = total / (usual * len(flow)) if usual > 0 else 0.0
    span = (books[-1].retrieved_at - books[0].retrieved_at).total_seconds()
    side = "the buying side" if total > 0 else "the selling side" if total < 0 else "neither side"
    return AgentOutput(
        f"Over {span:.0f} seconds and {len(books)} order books the pressure was on {side}.",
        {"imbalance": total, "relative": relative, "samples": len(books), "seconds": span},
        stance=squash(relative, 1.0),
        confidence=0.1,
    )


@D.agent(
    "cumulative_volume_delta",
    "Cumulative volume delta",
    purpose="Tracks whether buyers or sellers were the more eager side, and whether the price agrees.",
    method="Bought minus sold volume where the source reports it; otherwise an estimate from each bar's shape",
    minimum_bars=60,
    evidence=EvidenceLabel.PROXY_ESTIMATE,
    outputs={
        "measured": "True when the source reports who started each trade, false for an estimate",
        "how": "How the numbers were obtained",
        "last_20": "Net bought volume over 20 bars as a share of all volume",
        "disagreement": "Whether price and buying pressure point different ways",
    },
    limits=("For Indian shares the source does not say who started a trade, so the value is an estimate.",),
)
def cumulative_volume_delta(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    if not s.has_volume or s.volumes[-20:].sum() <= 0:
        raise NotApplicable("This source has no volume for the instrument.")
    delta = volume.cumulative_delta(s)
    share = float(delta.delta[-20:].sum() / s.volumes[-20:].sum())
    clash = volume.price_flow_divergence(s.closes, delta.cumulative)
    text = (
        f"Net {'buying' if share >= 0 else 'selling'} was {percent(abs(share))} of the volume over 20 bars "
        f"({'measured' if delta.measured else 'estimated'})."
    )
    if clash is not None:
        text += f" {clash.detail}"
    return AgentOutput(
        text,
        {
            "measured": delta.measured, "how": delta.method, "last_20": share,
            "disagreement": clash.kind if clash is not None else None,
        },
        stance=squash(share, 0.3),
        confidence=0.25 if delta.measured else 0.1,
    )  # fmt: skip


@D.agent(
    "trade_flow",
    "Trade flow",
    purpose="Studies single trades: who started them, how fast they come, and how large the big ones are.",
    method="Bought against sold quantity, trades per minute, share of the largest 5%, and price impact by regression",
    needs=(Need.TRADES,),
    outputs={
        "flow": "Totals of bought and sold quantity and the average price",
        "per_minute": "Trades per minute",
        "large_share": "Share of the volume in the largest 5% of trades",
        "price_impact": "Price change for each unit of net buying",
    },
    limits=("Needs a source that publishes each trade, such as Binance or Kraken.",),
)
def trade_flow(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    prints = ctx.trades()
    flow = volume.trade_delta(prints)
    minutes = max(1e-9, (prints[-1].timestamp - prints[0].timestamp).total_seconds() / 60)
    sizes = np.sort([p.quantity for p in prints])
    large = float(sizes[-max(1, len(sizes) // 20) :].sum() / sizes.sum())
    impact = None
    if len(prints) >= 200:
        try:
            impact = micro.kyle_lambda(prints)
        except JarvisError as exc:
            ctx.warn(exc.message)
    lean, pace = float(flow["imbalance"]), len(prints) / minutes
    return AgentOutput(
        f"{counted(len(prints), 'trade')}, {number(pace, 0 if pace >= 10 else 1)} per minute. "
        f"{'Buyers' if lean > 0 else 'Sellers'} started {percent((1 + abs(lean)) / 2, 0)} of the volume, and the "
        f"largest 5% of trades make up {percent(large, 0)} of it.",
        {"flow": flow, "per_minute": pace, "large_share": large, "price_impact": impact},
        stance=squash(lean, 0.4),
        confidence=0.15,
    )


class QuantityParams(AgentParams):
    quantity: float = Field(default=0, ge=0, le=1e12, description="Quantity to trade; 0 means 1% of a usual day")


@D.agent(
    "market_impact",
    "Market impact",
    purpose="Estimates how far an order of a given size would push the price against itself.",
    method="Square-root law: daily volatility times the root of the order's share of a day's volume",
    params=QuantityParams,
    minimum_bars=40,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "quantity": "Quantity that was assumed",
        "share_of_day": "The quantity as a share of an average day's volume",
        "impact": "Expected push as a fraction of the price",
        "cost": "That push in money for the whole order",
        "curve": "Impact at half, once, twice, and five times the quantity",
    },
    limits=("The square-root law is an average over many markets. Single orders vary widely.",),
)
def market_impact(ctx: AgentContext, params: QuantityParams) -> AgentOutput:
    s = ctx.daily(120, minimum=40)
    if not s.has_volume or s.volumes[-20:].sum() <= 0:
        raise NotApplicable("This source has no volume for the instrument.")
    daily, wild = float(s.volumes[-20:].mean()), float(log_returns(s)[-60:].std(ddof=1))
    item = ctx.instrument
    quantity = params.quantity or max(item.min_quantity, portfolio.round_down(daily * 0.01, item.lot_step))
    curve = {f"{m:g}x": micro.square_root_impact(quantity * m, daily, wild) for m in (0.5, 1, 2, 5)}
    push, price = curve["1x"], float(s.closes[-1])
    return AgentOutput(
        f"{plain(quantity)} {item.quantity_unit} is {percent(quantity / daily, 2)} of a usual day and would push the "
        f"price by about {percent(push, 2)}.",
        {
            "quantity": quantity, "share_of_day": quantity / daily, "impact": push,
            "cost": item.notional(quantity, price) * push, "curve": curve,
        },
    )  # fmt: skip


class SlippageParams(AgentParams):
    quantity: float = Field(
        default=0, ge=0, le=1e12, description="Quantity; 0 means about 10,000 in the currency of the price"
    )
    side: Literal["buy", "sell"] = Field(default="buy", description="buy or sell")


@D.agent(
    "slippage_estimation",
    "Slippage estimate",
    purpose="Estimates the difference between the price you see and the price you would get.",
    method="Walks the real order book when there is one; otherwise a quarter of the spread plus market impact",
    needs=(Need.BARS, Need.QUOTE, Need.ORDER_BOOK),
    params=SlippageParams,
    minimum_bars=40,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "method": "order_book or model",
        "quantity": "Quantity that was assumed",
        "per_unit": "Expected slippage for each unit, in price units",
        "fraction": "The same as a fraction of the price",
        "enough_depth": "Whether the order book could fill the quantity; unknown for the model",
    },
    limits=("Fast markets can slip far more than any estimate.",),
)
def slippage_estimation(ctx: AgentContext, params: SlippageParams) -> AgentOutput:
    quote = ctx.quote()
    s = ctx.daily(120, minimum=40)
    daily = float(s.volumes[-20:].mean()) if s.has_volume else 0.0
    item = ctx.instrument
    usual = portfolio.round_down(10_000 / (quote.mid * item.contract_size), item.lot_step)
    quantity = params.quantity or max(item.min_quantity, usual)
    middle, depth, short = quote.mid, None, ""
    try:
        book = ctx.order_books()[-1]
        walked = micro.walk_book(book, OrderSide.BUY if params.side == "buy" else OrderSide.SELL, quantity)
        # The book's own middle: the quote was asked for a moment earlier, and the price moves in between.
        middle = book.mid
        method, per_unit = "order_book", abs(float(walked["average_price"]) - middle)
        depth = bool(walked["enough_depth"])
        if not depth:
            short = f" The visible book holds only {plain(float(walked['filled']))} of it."
    except JarvisError:
        slip = estimate_slippage(
            quote.mid, quote.spread or assumed_spread(item, quote.mid), quantity,
            average_daily_quantity=daily or None, daily_volatility=float(log_returns(s)[-60:].std(ddof=1)),
        )  # fmt: skip
        method, per_unit = "model", slip.total
    share = per_unit / middle
    return AgentOutput(
        f"{'Buying' if params.side == 'buy' else 'Selling'} {plain(quantity)} {item.quantity_unit} would "
        f"{'cost' if params.side == 'buy' else 'bring'} about {percent(share, 3)} "
        f"{'more' if params.side == 'buy' else 'less'} than the middle price "
        f"({'from the order book' if method == 'order_book' else 'estimated'}).{short}",
        {"method": method, "quantity": quantity, "per_unit": per_unit, "fraction": share, "enough_depth": depth},
    )


@D.agent(
    "spread_analysis",
    "Spread analysis",
    purpose="Finds the cost of the gap between buying and selling price, and says how it was obtained.",
    method="Quoted spread when the source has both prices; otherwise two estimates from highs, lows, and closes",
    needs=(Need.BARS, Need.QUOTE),
    minimum_bars=60,
    outputs={
        "quoted": "Spread from the source, as a fraction of the price, if it has both prices",
        "from_highs_lows": "Corwin-Schultz estimate from daily highs and lows, as a fraction of the price",
        "from_closes": "Roll estimate from closes, as a fraction of the price, when it exists",
        "assumed": "Spread that the paper account assumes",
        "best": "The most reliable of these",
        "best_source": "Where it comes from",
    },
    limits=("Estimates from daily bars are rough for very liquid shares, where the spread is tiny.",),
)
def spread_analysis(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.daily(260, minimum=60)
    price = float(s.closes[-1])
    quoted = None
    try:
        quote = ctx.quote()
        if not quote.spread_is_estimated and quote.spread > 0:
            quoted = quote.spread / quote.mid
    except JarvisError as exc:
        ctx.warn(exc.message)
    ranges, closes = micro.corwin_schultz_spread(s) if has_range(s) else None, micro.roll_spread(s)
    assumed = assumed_spread(ctx.instrument, price) / price
    best, source = (quoted, "quoted") if quoted is not None else (assumed, "assumed")
    return AgentOutput(
        f"The spread is {percent(best, 3)} of the price ({source}).",
        {
            "quoted": quoted, "from_highs_lows": ranges, "from_closes": closes, "assumed": assumed, "best": best,
            "best_source": source,
        },
    )  # fmt: skip


@D.agent(
    "auction_dynamics",
    "Opening and closing",
    purpose="Studies how the market opens and closes: gaps, how often they fill, and volume at the edges of the day.",
    method="Opening gaps in average ranges over the past year; volume in the first and last 15 minutes when available",
    minimum_bars=60,
    outputs={
        "last_gap": "Today's or the last opening gap as a fraction",
        "gap_in_ranges": "The same in average ranges",
        "fill_rate": "Share of comparable gaps that closed the same day",
        "comparable_gaps": "How many comparable gaps there were",
        "edges": "Share of the day's volume in the first and last 15 minutes",
    },
    limits=("The order book inside the auction is not published by the connected sources.",),
)
def auction_dynamics(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    if ctx.instrument.calendar.kind == "continuous":
        raise NotApplicable("This market never closes, so it has no opening or closing auction.")
    s = ctx.ranged(ctx.daily(260, minimum=60))
    unit = np.mean(s.highs[-60:] - s.lows[-60:])
    gaps = s.opens[1:] - s.closes[:-1]
    filled = np.where(gaps > 0, s.lows[1:] <= s.closes[:-1], s.highs[1:] >= s.closes[:-1])
    size = float(gaps[-1])
    alike = (np.sign(gaps[:-1]) == np.sign(size)) & (np.abs(gaps[:-1]) >= max(0.25 * unit, 0.5 * abs(size)))
    rate = float(filled[:-1][alike].mean()) if alike.sum() >= 5 else None
    edges = None
    try:
        intraday = ctx.bars(500, Timeframe.M15, minimum=80)
        edges = micro.closing_auction_share(intraday, list(volume.session_ids(intraday, ctx.instrument.calendar)))
    except JarvisError as exc:
        ctx.warn(f"No 15-minute volume: {exc.message}")
    text = f"The last session opened {percent(size / s.closes[-2], 2)} away from the close before it."
    if rate is not None:
        text += f" Of {int(alike.sum())} similar gaps, {percent(rate, 0)} closed the same day."
    return AgentOutput(
        text,
        {
            "last_gap": size / s.closes[-2], "gap_in_ranges": size / unit if unit > 0 else 0.0, "fill_rate": rate,
            "comparable_gaps": int(alike.sum()), "edges": edges,
        },
    )  # fmt: skip


@D.agent(
    "liquidity_sweep",
    "Liquidity sweeps",
    purpose="Finds moves that crossed an old high or low for a moment, and checks what usually followed.",
    method="Bars that pierce a confirmed swing and close back; then the average move over the next five bars",
    minimum_bars=120,
    outputs={
        "last_sweep": "The newest sweep, if it is recent",
        "past_sweeps": "How many there were in the sample",
        "average_after": "Average move in the sweep's direction over the next five bars",
        "chance": "p-value of that average",
    },
    limits=("Nobody can see from bars whether stop orders were really hit.",),
)
def liquidity_sweep(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.ranged(ctx.bars())
    sweeps = liquidity_sweeps(s)
    after = [math.log(s.closes[x.index + 5] / s.closes[x.index]) * x.direction for x in sweeps if x.index + 5 < len(s)]
    average = float(np.mean(after)) if after else None
    chance = None
    if len(after) >= 10:
        spread = float(np.std(after, ddof=1)) / math.sqrt(len(after))
        chance = math.erfc(abs(float(np.mean(after))) / spread / math.sqrt(2)) if spread > 0 else None
    newest = sweeps[-1] if sweeps and sweeps[-1].index >= len(s) - 5 else None
    works = chance is not None and chance < 0.05 and average is not None and average > 0
    text = (
        f"The price crossed {ctx.price(newest.level)} for a moment and came back."
        if newest
        else "There is no recent sweep."
    )
    if average is not None and len(after) >= 10:
        text += (
            f" After {len(after)} earlier sweeps the price moved {percent(abs(average), 2)} "
            f"{'the expected way' if average >= 0 else 'against the expected way'}"
            + ("." if works else ", which can be chance." if chance is None or chance >= 0.05 else ", so they misled.")
        )
    return AgentOutput(
        text,
        {"last_sweep": newest, "past_sweeps": len(sweeps), "average_after": average, "chance": chance},
        stance=newest.direction * (0.5 if works else 0.15) if newest else 0.0,
        confidence=0.3 if newest and works else 0.05,
    )


@D.agent(
    "execution_quality",
    "Execution quality",
    purpose="Measures what trading cost your paper account, split into spread and slippage, charges, and delay.",
    method="Implementation shortfall of every opening fill against the price when the order was placed",
    needs=(Need.ACCOUNT,),
    outputs={
        "orders": "Filled orders that were measured",
        "average_shortfall": "Average cost against the price at order time, as a fraction",
        "charges": "Average commission and taxes as a fraction of the value",
        "worst": "The five most expensive fills",
        "by_type": "Average shortfall for each order type",
    },
    limits=("Paper fills are simulated, so this measures the model of costs and not a real broker.",),
)
def execution_quality(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    orders = {o["order_id"]: o for o in ctx.account.orders()}
    rows = []
    for fill in ctx.account.fills():
        order = orders.get(fill["order_id"])
        if fill["kind"] != "open" or order is None or not order["requested_price"]:
            continue
        side = OrderSide(fill["side"])
        quality = micro.execution_quality(
            side, float(order["requested_price"]), [(fill["fill_price"], fill["quantity"])]
        )
        value = float(fill["fill_price"]) * float(fill["quantity"])
        rows.append(
            {
                "order_id": order["order_id"], "instrument": order["instrument"], "order_type": order["order_type"],
                "shortfall": float(quality["shortfall_bps"] or 0.0) / 10_000,
                "charges": float(fill["commission"]) / (value * float(fill.get("fx_rate") or 1.0)) if value else 0.0,
            }
        )  # fmt: skip
    if not rows:
        raise InsufficientDataError("There are no filled paper orders to measure yet.")
    average, charges = (float(np.mean([r[k] for r in rows])) for k in ("shortfall", "charges"))
    kinds = sorted({str(r["order_type"]) for r in rows})
    return AgentOutput(
        f"{counted(len(rows), 'fill')} cost {percent(average, 3)} against the price at order time, plus "
        f"{percent(charges, 3)} in charges.",
        {
            "orders": len(rows), "average_shortfall": average, "charges": charges,
            "worst": sorted(rows, key=lambda r: -float(r["shortfall"]))[:5],
            "by_type": {k: float(np.mean([r["shortfall"] for r in rows if r["order_type"] == k])) for k in kinds},
        },
    )  # fmt: skip
