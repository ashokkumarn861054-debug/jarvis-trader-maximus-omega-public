"""Division B: reading the price chart."""

from __future__ import annotations

import math
from typing import Any, Literal

import numpy as np
from pydantic import Field

from core.contracts.market import FloatArray
from core.contracts.vocabulary import Timeframe
from core.exceptions import InsufficientDataError, NoMarketDataError
from services.agents.framework import AgentContext, AgentOutput, AgentParams, Division, NotApplicable
from services.agents.tools import counted, last, log_returns, move, number, percent, side_word, squash
from services.quantitative import forecasting, statistics, structure, volatility, volume
from services.quantitative import indicators as ind

B = Division("B")


@B.agent(
    "trend",
    "Trend",
    purpose="Says whether there is a trend, which way it points, and how strong it is.",
    method="Order of the 20, 50, and 200-bar averages, ADX, and SuperTrend, with equal votes",
    minimum_bars=210,
    outputs={
        "averages_in_order": "1 when short averages are above long ones, -1 for the opposite, 0 when mixed",
        "adx": "Strength of the trend from 0 to 100; above 25 is a trend",
        "supertrend": "Direction of SuperTrend",
        "slope": "Slope of the 50-bar average, in average ranges per bar",
        "trending": "Whether ADX confirms a trend",
    },
    limits=("Averages follow the price, so a trend is seen only after it has begun.",),
)
def trend(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    fast, middle, slow = (last(ind.ema(s.closes, n)) for n in (20, 50, 200))
    order = 1 if fast > middle > slow else -1 if fast < middle < slow else 0
    strength = ind.adx(s.highs, s.lows, s.closes)
    adx, above = last(strength.adx), last(strength.plus) > last(strength.minus)
    flip = int(ind.supertrend(s.highs, s.lows, s.closes).direction[-1])
    average_range = last(ind.atr(s.highs, s.lows, s.closes))
    steep = last(ind.slope(ind.ema(s.closes, 50)[60:], 10)) / average_range if average_range > 0 else 0.0
    trending = adx >= 25
    vote = (order + flip + (1 if above else -1)) / 3
    return AgentOutput(
        f"{'A clear trend' if trending else 'No clear trend'} (ADX {adx:.0f}); the averages, SuperTrend, and direction "
        f"lines point {side_word(vote)}.",
        {"averages_in_order": order, "adx": adx, "supertrend": flip, "slope": steep, "trending": trending},
        stance=vote,
        confidence=min(1.0, adx / 50),
    )


@B.agent(
    "support_resistance",
    "Support and resistance",
    purpose="Finds the prices where the market has turned before and how far away the nearest ones are.",
    method="Groups confirmed turning points that lie close together and counts how often each was touched",
    minimum_bars=80,
    outputs={
        "support": "Nearest level below the price",
        "resistance": "Nearest level above the price",
        "room_down": "Distance to support in average ranges",
        "room_up": "Distance to resistance in average ranges",
        "levels": "All levels, strongest first",
    },
    limits=("A level describes the past. Nothing forces the price to respect it again.",),
)
def support_resistance(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    levels = structure.price_levels(s)
    below, above = structure.nearest_levels(levels)
    price, unit = float(s.closes[-1]), last(ind.atr(s.highs, s.lows, s.closes))
    down = (price - below.price) / unit if below and unit > 0 else None
    up = (above.price - price) / unit if above and unit > 0 else None
    parts = []
    if below:
        parts.append(
            f"support at {ctx.price(below.price)} ({below.touches} touches, {number(down, 1)} average ranges away)"
        )
    if above:
        parts.append(
            f"resistance at {ctx.price(above.price)} ({above.touches} touches, {number(up, 1)} average ranges away)"
        )
    return AgentOutput(
        f"The nearest {'levels are' if len(parts) > 1 else 'level is'} {' and '.join(parts)}."
        if parts
        else "No price was tested twice in these bars.",
        {
            "support": below, "resistance": above, "room_down": down, "room_up": up,
            "levels": sorted(levels, key=lambda v: -v.strength)[:12],
        },
    )  # fmt: skip


@B.agent(
    "market_structure",
    "Market structure",
    purpose="Follows the sequence of higher and lower turning points and reports when that sequence breaks.",
    method="Labels confirmed swings (HH, HL, LH, LL) and marks closes beyond the last swing",
    minimum_bars=60,
    outputs={
        "trend": "uptrend, downtrend, or range",
        "recent_swings": "The newest labelled turning points",
        "last_break": "The newest close beyond a turning point",
        "last_high": "Last confirmed high",
        "last_low": "Last confirmed low",
    },
    limits=("A turning point is confirmed three bars later, so the newest one can still be missing.",),
)
def market_structure(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    found = structure.market_structure(s)
    view = found.as_dict()
    recent = view["swings"][-6:]
    newest = found.breaks[-1] if found.breaks else None
    fresh = newest is not None and len(s) - 1 - newest.index <= 5
    shape = "an uptrend" if found.trend > 0 else "a downtrend" if found.trend < 0 else "a range"
    text = f"The turning points form {shape}."
    if newest is not None and fresh:
        kind = "a change of character" if newest.event is structure.StructureEvent.CHANGE_OF_CHARACTER else "a break"
        text += f" There was {kind} {'above' if newest.direction > 0 else 'below'} {ctx.price(newest.level)} recently."
    stance = 0.6 * found.trend + (0.4 * newest.direction if fresh and newest is not None else 0.0)
    return AgentOutput(
        text,
        {
            "trend": view["trend"], "recent_swings": recent, "last_high": found.last_high, "last_low": found.last_low,
            "last_break": view["breaks"][-1] if view["breaks"] else None,
        },
        stance=max(-1.0, min(1.0, stance)),
        confidence=0.5 if len(recent) >= 4 else 0.25,
    )  # fmt: skip


@B.agent(
    "price_action",
    "Price action",
    purpose="Reads the newest bars themselves: who closed in control, whether ranges narrow, and open zones.",
    method="Close position inside the range, inside and outside bars, narrowest of seven, unfilled gaps, order blocks",
    minimum_bars=30,
    outputs={
        "close_position": "Where the last bar closed: 0 at its low, 1 at its high",
        "bar_kind": "inside, outside, or ordinary bar",
        "narrowest_of_seven": "Whether the last range is the narrowest of seven",
        "open_gaps": "Price zones that were jumped over and not traded since",
        "order_blocks": "The last opposite bar before a large move, where price has not come back since",
        "five_bar_push": "Average close position over five bars, from -1 to 1",
    },
    limits=("A few bars say little on their own; other agents add the wider view.",),
)
def price_action(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.ranged(ctx.bars())
    ranges = s.highs - s.lows
    safe = np.where(ranges > 0, ranges, np.nan)
    position = (s.closes - s.lows) / safe
    inside = bool(s.highs[-1] < s.highs[-2] and s.lows[-1] > s.lows[-2])
    outside = bool(s.highs[-1] > s.highs[-2] and s.lows[-1] < s.lows[-2])
    kind = "inside" if inside else "outside" if outside else "ordinary"
    narrow = bool(ranges[-1] <= ranges[-7:].min())
    push = float(np.nan_to_num(np.nanmean(position[-5:]) * 2 - 1)) if np.isfinite(position[-5:]).any() else 0.0
    gaps = [
        {"low": g.low, "high": g.high, "direction": g.direction, "bars_ago": len(s) - 1 - g.index}
        for g in structure.fair_value_gaps(s)
        if not g.filled
    ][-5:]
    blocks = [
        {"low": b.low, "high": b.high, "direction": b.direction, "bars_ago": len(s) - 1 - b.index}
        for b in structure.order_blocks(s)
        if not b.revisited
    ][-5:]
    where = last(position)
    note = " Its range is the narrowest of seven, which often comes before a larger move." if narrow else ""
    closed = f"that closed {percent(where, 0)} of the way up its range" if ranges[-1] > 0 else "with a single price"
    return AgentOutput(
        f"The last bar is an {kind} bar {closed}.{note}",
        {
            "close_position": where, "bar_kind": kind, "narrowest_of_seven": narrow, "open_gaps": gaps,
            "order_blocks": blocks, "five_bar_push": push,
        },
        stance=max(-1.0, min(1.0, push)),
        confidence=0.2,
    )  # fmt: skip


@B.agent(
    "candlestick",
    "Candlestick patterns",
    purpose="Names candlestick patterns and checks how often each one actually worked on this instrument.",
    method="Pattern rules, then the share of past appearances followed by a move in the pattern's direction",
    minimum_bars=120,
    outputs={
        "patterns": "Patterns in the last three bars",
        "track_record": "For each: past cases, success rate after five bars, and the usual rate without a pattern",
    },
    limits=("Rare patterns have too few past cases to judge. The success rate then says nothing.",),
)
def candlestick(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.ranged(ctx.bars())
    everything = structure.candle_patterns(s, lookback=len(s) - 5)
    recent = [p for p in everything if p.index >= len(s) - 3]
    ahead = np.full(len(s), np.nan)
    ahead[:-5] = s.closes[5:] / s.closes[:-5] - 1
    usual = {1: float(np.nanmean(ahead > 0)), -1: float(np.nanmean(ahead < 0))}
    record, stance = [], 0.0
    for name in dict.fromkeys(p.name for p in recent):
        direction = next(p.direction for p in recent if p.name == name)
        past = [p.index for p in everything if p.name == name and p.index < len(s) - 5]
        won = [ahead[i] * direction > 0 for i in past] if direction else []
        rate = float(np.mean(won)) if won else None
        base = usual.get(direction)
        proven = (
            rate is not None and base is not None and len(won) >= 20 and rate > base + 1.64 * math.sqrt(0.25 / len(won))
        )
        record.append({"pattern": name, "cases": len(past), "success_rate": rate, "usual_rate": base, "proven": proven})
        stance += direction * (0.5 if proven else 0.15)
    names = ", ".join(p.name.replace("_", " ") for p in recent)
    helped = [str(r["pattern"]).replace("_", " ") for r in record if r["proven"]]
    text = (
        f"The last three bars show: {names}." if recent else "There is no candlestick pattern in the last three bars."
    )
    if recent:
        text += (
            f" On this instrument {', '.join(helped)} worked better than chance."
            if helped
            else (" None of them has worked better than chance on this instrument.")
        )
    return AgentOutput(
        text,
        {"patterns": recent, "track_record": record},
        stance=max(-1.0, min(1.0, stance)) if recent else None,
        confidence=(0.4 if helped else 0.1) if recent else None,
    )


_HIGHER = {
    Timeframe.M1: (Timeframe.M15, Timeframe.H1), Timeframe.M5: (Timeframe.M30, Timeframe.H4),
    Timeframe.M15: (Timeframe.H1, Timeframe.D1), Timeframe.M30: (Timeframe.H4, Timeframe.D1),
    Timeframe.H1: (Timeframe.D1, Timeframe.W1), Timeframe.H4: (Timeframe.D1, Timeframe.W1),
    Timeframe.D1: (Timeframe.W1, Timeframe.MN1),
}  # fmt: skip


@B.agent(
    "multi_timeframe",
    "Several timeframes",
    purpose="Checks whether the chosen timeframe agrees with the two larger ones above it.",
    method="Direction of each timeframe from its price against the 20-bar average and that average's slope",
    minimum_bars=30,
    outputs={"directions": "Direction on each timeframe", "agreement": "1 when all agree, lower when they do not"},
    limits=("Uses completed bars only, so the running week or month is not included.",),
)
def multi_timeframe(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    frames = [ctx.timeframe, *_HIGHER.get(ctx.timeframe, ())]
    if len(frames) < 2:
        raise NotApplicable("There is no larger timeframe above this one.")
    found: dict[str, float] = {}
    for frame in frames:
        try:
            s = ctx.bars(120, frame, minimum=26)
        except (InsufficientDataError, NoMarketDataError) as exc:
            if frame is ctx.timeframe:
                raise
            ctx.warn(exc.message)
            continue
        average = ind.sma(s.closes, 20)
        found[frame.value] = (np.sign(s.closes[-1] - average[-1]) + np.sign(average[-1] - average[-6])) / 2
    if len(found) < 2:
        raise InsufficientDataError("Only one timeframe has enough bars, so there is nothing to compare.")
    votes = list(found.values())
    agreement = abs(sum(votes)) / len(votes)
    words = ", ".join(f"{k} {side_word(v)}" for k, v in found.items())
    return AgentOutput(
        f"Against the 20-bar averages: {words}. {'They agree.' if agreement == 1 else 'They do not all agree.'}",
        {"directions": found, "agreement": agreement},
        stance=float(np.mean(votes)),
        confidence=0.2 + 0.4 * agreement,
    )


@B.agent(
    "momentum",
    "Momentum",
    purpose="Measures the speed of the move and whether it is speeding up, fading, or stretched.",
    method="RSI, MACD histogram, rate of change against its own history, and divergence between price and RSI",
    minimum_bars=80,
    outputs={
        "rsi": "RSI over 14 bars",
        "macd_histogram": "MACD minus its signal, in average ranges",
        "speed": "20-bar change in standard deviations of its history",
        "divergence": "Direction in which RSI contradicts the price, if it does",
        "stretched": "Whether RSI is beyond 70 or 30",
    },
    limits=("Momentum often continues, and it can also end without warning.",),
)
def momentum(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    rsi = ind.rsi(s.closes)
    unit = last(ind.atr(s.highs, s.lows, s.closes))
    histogram = last(ind.macd(s.closes).histogram) / unit if unit > 0 else 0.0
    change = ind.roc(s.closes, 20)
    known = change[np.isfinite(change)]
    speed = float((known[-1] - known.mean()) / known.std(ddof=1)) if len(known) > 20 and known.std() > 0 else 0.0
    clash = structure.oscillator_divergence(s, rsi)
    now = last(rsi)
    stretched = now >= 70 or now <= 30
    stance = 0.5 * squash((now - 50) / 15) + 0.3 * squash(histogram, 0.3) + 0.2 * squash(speed, 1.5)
    text = f"RSI is {now:.0f} and momentum points {side_word(stance)}."
    if stretched:
        text += " The move is stretched."
    if clash is not None:
        stance += 0.3 * clash[0]
        text += f" RSI contradicts the last {'low' if clash[0] > 0 else 'high'}, a warning that the move is tiring."
    return AgentOutput(
        text,
        {
            "rsi": now, "macd_histogram": histogram, "speed": speed, "divergence": clash[0] if clash else None,
            "stretched": stretched,
        },
        stance=max(-1.0, min(1.0, stance)),
        confidence=0.35,
    )  # fmt: skip


def _volatility_ahead(returns: FloatArray, yearly_factor: float) -> dict[str, Any] | None:
    """GARCH fitted on the older 70% and compared with a weighted average on the rest. The better one forecasts."""
    if len(returns) < 300:
        return None
    cut = int(len(returns) * 0.7)
    try:
        fit = volatility.fit_garch(returns[:cut])
        squared = (returns[cut:] - fit.mu) ** 2
        garch = forecasting.qlike(fit.variance_for(returns)[cut:], squared)
        average = forecasting.qlike(volatility.ewma_variance(returns)[cut:], squared)
        better = garch < average
        variance = volatility.fit_garch(returns).next_variance if better else volatility.ewma_next_variance(returns)
    except InsufficientDataError:
        return None
    return {
        "yearly": math.sqrt(variance) * yearly_factor,
        "method": "garch" if better else "weighted_average",
        "garch_loss": garch,
        "weighted_average_loss": average,
        "tested_bars": len(returns) - cut,
    }


@B.agent(
    "volatility",
    "Volatility",
    purpose="Says how large moves are at present, whether that is unusual, and what range to expect next.",
    method="Yang-Zhang volatility, its percentile, a clustering test, Bollinger bands inside Keltner bands, and a "
    "GARCH forecast that is used only if it beats a weighted average on unseen bars",
    minimum_bars=80,
    outputs={
        "yearly": "Volatility of the last 30 bars as a yearly figure",
        "percentile": "Share of past periods that were calmer",
        "clustered": "Whether large moves tend to follow large moves",
        "squeeze": "Whether volatility is squeezed",
        "expected_range": "Usual size of the next bar in price units",
        "forecast": "Next bar's volatility as a yearly figure, the method used, and how GARCH did on unseen bars",
    },
    limits=(
        "The expected range is an average. Single bars are often much larger.",
        "The volatility forecast needs 300 bars and says nothing about direction.",
    ),
)
def volatility_agent(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    yearly = volatility.yang_zhang(s.tail(30)) * volatility.annualisation(s, ctx.instrument.calendar)
    rank = volatility.volatility_percentile(s)
    clustered = volatility.arch_test(log_returns(s)).clustered
    bands, channel = ind.bollinger(s.closes), ind.keltner(s.highs, s.lows, s.closes)
    squeeze = bool(last(bands.upper) < last(channel.upper) and last(bands.lower) > last(channel.lower))
    expected = last(ind.atr(s.highs, s.lows, s.closes))
    ahead = _volatility_ahead(log_returns(s), volatility.annualisation(s, ctx.instrument.calendar))
    text = f"Yearly volatility is {percent(yearly, 0)}, higher than in {percent(rank, 0)} of past periods."
    if ahead:
        change = ahead["yearly"] / yearly if yearly > 0 else 1.0
        way = "lower" if change < 0.8 else "higher" if change > 1.25 else "about the same"
        text += f" The forecast for the next bar is {way}: {percent(ahead['yearly'], 0)} a year."
    if squeeze:
        text += " The bands are squeezed, so a larger move may follow, in either direction."
    return AgentOutput(
        text,
        {
            "yearly": yearly, "percentile": rank, "clustered": clustered, "squeeze": squeeze,
            "expected_range": expected, "forecast": ahead,
        },
    )  # fmt: skip


@B.agent(
    "volume",
    "Volume",
    purpose="Checks whether trading volume supports the price move.",
    method="Volume against its 20-bar average, on-balance volume, and volume on rising against falling bars",
    minimum_bars=60,
    outputs={
        "relative_volume": "Last volume divided by its average",
        "rising_share": "Share of the last 20 bars' volume that traded on rising bars",
        "balance_slope": "Direction of on-balance volume over 20 bars, from -1 to 1",
        "confirms": "Whether volume and price point the same way",
    },
    limits=("Exchange volume only. Trades outside the exchange are not included.",),
)
def volume_agent(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    if not s.has_volume:
        raise NotApplicable("This source has no volume for the instrument.")
    relative = last(volume.relative_volume(s))
    up = np.diff(s.closes[-21:]) > 0
    traded = s.volumes[-20:]
    rising = float(traded[up].sum() / traded.sum()) if traded.sum() > 0 else math.nan
    balance = ind.obv(s.closes, s.volumes)
    flow = squash(last(ind.slope(balance, 20)) / (float(np.mean(traded)) or 1.0), 0.5)
    change = move(s, 20)
    confirms = bool(np.sign(flow) == np.sign(change))
    stance = 0.5 * flow + 0.5 * (2 * rising - 1) if math.isfinite(rising) else 0.0
    return AgentOutput(
        f"Volume is {number(relative, 1)} times its average, and {percent(rising, 0)} of recent volume traded on "
        f"rising bars. It {'supports' if confirms else 'does not support'} the price move.",
        {"relative_volume": relative, "rising_share": rising, "balance_slope": flow, "confirms": confirms},
        stance=max(-1.0, min(1.0, stance)),
        confidence=0.3 if confirms else 0.15,
    )


@B.agent(
    "vwap",
    "Volume-weighted average price",
    purpose="Compares the price with the average price actually paid, for the day or since the last turning point.",
    method="Session VWAP inside the day; VWAP anchored at the last confirmed swing on daily and larger bars",
    minimum_bars=30,
    outputs={
        "vwap": "Volume-weighted average price",
        "kind": "session or anchored",
        "anchor": "Time from which it is counted",
        "distance": "Price minus VWAP in standard deviations of the price around it",
        "above": "Whether the price is above",
    },
    limits=("Large traders use it as a yardstick, which does not make it a level that must hold.",),
)
def vwap(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    if not s.has_volume or s.volumes.sum() <= 0:
        raise NotApplicable("VWAP needs volume, and this source has none for the instrument.")
    if s.timeframe.is_intraday:
        bands, kind = volume.session_vwap(s, ctx.instrument.calendar), "session"
        days = volume.session_ids(s, ctx.instrument.calendar)
        anchor = int(np.flatnonzero(days == days[-1])[0])
    else:
        swings = structure.find_swings(s.highs, s.lows)
        anchor = swings[-1].index if swings else max(0, len(s) - 60)
        bands, kind = volume.anchored_vwap(s, anchor), "anchored"
    level, price = last(bands.vwap), float(s.closes[-1])
    width = (last(bands.upper) - level) / 2
    distance = (price - level) / width if width > 0 else 0.0
    return AgentOutput(
        f"The price is {'above' if price > level else 'below'} the {kind} VWAP of {ctx.price(level)}, "
        f"{abs(distance):.1f} deviations away.",
        {
            "vwap": level, "kind": kind, "anchor": s.candles[anchor].timestamp, "distance": distance,
            "above": price > level,
        },
        stance=squash(distance, 2.0),
        confidence=0.25,
    )  # fmt: skip


@B.agent(
    "volume_profile",
    "Volume profile",
    purpose="Shows at which prices most shares changed hands and whether the price is inside that zone.",
    method="Spreads each bar's volume over its range and finds the busiest price and the zone with 70% of volume",
    minimum_bars=60,
    outputs={
        "busiest_price": "Price with the most volume",
        "zone_low": "Lower edge of the zone with 70% of the volume",
        "zone_high": "Upper edge of that zone",
        "position": "above, inside, or below the zone",
        "thin_zones": "Prices with little volume, which are often crossed quickly",
    },
    limits=("Bars do not show the exact price of each trade, so volume inside a bar is spread evenly.",),
)
def volume_profile(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    if not s.has_volume or s.volumes.sum() <= 0:
        raise NotApplicable("A volume profile needs volume, and this source has none for the instrument.")
    found = volume.volume_profile(s)
    price = float(s.closes[-1])
    place = "above" if price > found.value_area_high else "below" if price < found.value_area_low else "inside"
    return AgentOutput(
        f"Most volume traded at {ctx.price(found.point_of_control)}. The price is {place} the main zone from "
        f"{ctx.price(found.value_area_low)} to {ctx.price(found.value_area_high)}.",
        {
            "busiest_price": found.point_of_control, "zone_low": found.value_area_low,
            "zone_high": found.value_area_high, "position": place, "thin_zones": found.low_volume_nodes,
        },
        stance={"above": 0.3, "below": -0.3, "inside": 0.0}[place],
        confidence=0.2,
    )  # fmt: skip


@B.agent(
    "market_profile",
    "Market profile",
    purpose="Shows at which prices the market spent most time, and describes the day by its first hour.",
    method="Counts how many bars traded at each price; inside the day it adds the range of the first 60 minutes",
    minimum_bars=40,
    outputs={
        "fairest_price": "Price at which most time was spent",
        "zone_low": "Lower edge of the zone with 70% of the time",
        "zone_high": "Upper edge of that zone",
        "first_hour": "High and low of the first hour, for intraday bars",
        "day_type": "Whether the day stayed in, or moved out of, its first-hour range",
    },
    limits=("Time at a price is not volume. The two can disagree.",),
)
def market_profile(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    calendar = ctx.instrument.calendar
    hour = kind = None
    used = s
    if s.timeframe.is_intraday:
        days = volume.session_ids(s, calendar)
        today = np.flatnonzero(days == days[-1])
        if len(today) >= 4:
            used = s.slice(int(today[0]), len(s))
            hour = volume.initial_balance(s, calendar)
            high, low = hour.get("high"), hour.get("low")
            if high is not None and low is not None:
                over, under = used.highs.max() > high, used.lows.min() < low
                kind = (
                    "moved out both ways"
                    if over and under
                    else ("moved up out of it" if over else "moved down out of it" if under else "stayed inside it")
                )
    found = volume.market_profile(used, bins=min(40, max(10, len(used))))
    text = (
        f"Most time was spent at {ctx.price(found.point_of_control)}, mainly between "
        f"{ctx.price(found.value_area_low)} and {ctx.price(found.value_area_high)}."
    )
    if kind:
        text += f" After the first hour's range the day {kind}."
    return AgentOutput(
        text,
        {
            "fairest_price": found.point_of_control, "zone_low": found.value_area_low,
            "zone_high": found.value_area_high, "first_hour": hour, "day_type": kind,
        },
    )  # fmt: skip


@B.agent(
    "breakout_detection",
    "Breakout detection",
    purpose="Reports a close beyond the 20-bar range and how convincing it is.",
    method="Close beyond the earlier range, its distance in average ranges, volume, and whether it held",
    minimum_bars=60,
    outputs={
        "breakout": "The breakout, if there is one",
        "convincing": "Whether it held with more than usual volume or distance",
        "range_high": "High of the last 20 bars before now",
        "range_low": "Low of the last 20 bars before now",
    },
    limits=("Many breakouts fail. The strategy tests show how often on this instrument.",),
)
def breakout_detection(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    found = structure.detect_breakout(s)
    high, low = float(s.highs[-21:-1].max()), float(s.lows[-21:-1].min())
    if found is None:
        return AgentOutput(
            f"No breakout: the price is inside its 20-bar range of {ctx.price(low)} to {ctx.price(high)}.",
            {"breakout": None, "convincing": False, "range_high": high, "range_low": low},
            stance=0.0,
            confidence=0.2,
        )
    busy = found.volume_ratio is not None and found.volume_ratio >= 1.5
    convincing = found.held and (busy or found.margin_atr >= 0.5)
    way = "above" if found.direction > 0 else "below"
    return AgentOutput(
        f"The price broke {way} {ctx.price(found.level)} by {found.margin_atr:.1f} average ranges and "
        f"{'held' if found.held else 'came back'}{', with strong volume' if busy else ''}.",
        {"breakout": found, "convincing": convincing, "range_high": high, "range_low": low},
        stance=found.direction * (0.7 if convincing else 0.25 if found.held else -0.2),
        confidence=0.5 if convincing else 0.2,
    )


@B.agent(
    "reversal_detection",
    "Reversal detection",
    purpose="Collects separate signs that a move is ending. One sign alone is not enough.",
    method="Counts divergence, a sweep of an old level, a stretched price, and a change in the turning points",
    minimum_bars=100,
    outputs={
        "signs_up": "Signs of a turn upwards",
        "signs_down": "Signs of a turn downwards",
        "likely": "Whether at least two independent signs agree",
    },
    limits=("Strong trends produce many false reversal signs.",),
)
def reversal_detection(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    signs: dict[int, list[str]] = {1: [], -1: []}
    clash = structure.oscillator_divergence(s, ind.rsi(s.closes))
    if clash is not None:
        signs[clash[0]].append("RSI contradicts the last extreme")
    recent = [x for x in structure.liquidity_sweeps(s) if x.index >= len(s) - 5]
    if recent:
        signs[recent[-1].direction].append(f"the price briefly crossed {ctx.price(recent[-1].level)} and came back")
    stretch = last(ind.zscore(s.closes, 20))
    if abs(stretch) >= 2:
        signs[-1 if stretch > 0 else 1].append(f"the price is {abs(stretch):.1f} deviations from its average")
    breaks = structure.market_structure(s).breaks
    if breaks and breaks[-1].event is structure.StructureEvent.CHANGE_OF_CHARACTER and breaks[-1].index >= len(s) - 5:
        signs[breaks[-1].direction].append("the order of highs and lows changed")
    lead = 1 if len(signs[1]) > len(signs[-1]) else -1 if len(signs[-1]) > len(signs[1]) else 0
    likely = lead != 0 and len(signs[lead]) >= 2
    text = (
        f"Signs of a turn {'up' if lead > 0 else 'down'}: {'; '.join(signs[lead])}."
        if lead
        else "There are no clear signs of a turn."
    )
    return AgentOutput(
        text,
        {"signs_up": signs[1], "signs_down": signs[-1], "likely": likely},
        stance=lead * min(1.0, 0.25 * len(signs[lead])) if lead else 0.0,
        confidence=0.4 if likely else 0.15,
    )


@B.agent(
    "chart_pattern",
    "Chart patterns",
    purpose="Looks for double tops and bottoms, triangles, and head-and-shoulders shapes.",
    method="Fits confirmed turning points to each shape and gives the price that would confirm or disprove it",
    minimum_bars=80,
    outputs={
        "patterns": "Shapes found, newest first",
        "active": "The newest shape that is still open or just confirmed",
    },
    limits=("Shapes are partly in the eye of the beholder. The fit value says how clean each one is.",),
)
def chart_pattern(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    found = sorted(structure.chart_patterns(s), key=lambda p: -p.end)
    active = next((p for p in found if len(s) - 1 - p.end <= 20), None)
    if active is None:
        return AgentOutput(
            "There is no chart pattern near the present price.", {"patterns": found[:6], "active": None}, stance=0.0,
            confidence=0.1,
        )  # fmt: skip
    state = "confirmed" if active.confirmed else f"not confirmed before a close beyond {ctx.price(active.trigger)}"
    return AgentOutput(
        f"A {active.name.replace('_', ' ')} is {state}. It fails at {ctx.price(active.invalidation)}.",
        {"patterns": found[:6], "active": active},
        stance=active.direction * (0.6 if active.confirmed else 0.2),
        confidence=0.35 if active.confirmed else 0.15,
    )


@B.agent(
    "indicator_confluence",
    "Indicator agreement",
    purpose="Counts how many different kinds of evidence agree, without counting similar indicators twice.",
    method="One vote each for trend, momentum, position in the range, and volume; related indicators share a vote",
    minimum_bars=120,
    outputs={
        "votes": "Vote of each family from -1 to 1",
        "agreement": "Share of the votes on the leading side",
        "independent_votes": "How many votes are left after removing overlap between the families",
    },
    limits=("Agreement between indicators is not proof, because all of them come from the same prices.",),
)
def indicator_confluence(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars()
    c, h, low = s.closes, s.highs, s.lows
    unit = ind.atr(h, low, c)
    with np.errstate(invalid="ignore", divide="ignore"):
        families = {
            "trend": np.tanh((ind.ema(c, 20) - ind.ema(c, 50)) / unit),
            "momentum": (np.tanh((ind.rsi(c) - 50) / 15) + np.tanh(ind.macd(c).histogram / unit * 3)) / 2,
            "range_position": np.clip(ind.donchian(h, low, 20).position(c) * 2 - 1, -1, 1),
        }
        if s.has_volume and s.volumes.sum() > 0:
            families["volume"] = np.clip((ind.mfi(h, low, c, s.volumes) - 50) / 30, -1, 1)
    votes = {k: last(v) for k, v in families.items() if math.isfinite(last(v))}
    table = np.column_stack([families[k] for k in votes])
    table = table[np.isfinite(table).all(axis=1)]
    with np.errstate(invalid="ignore", divide="ignore"):  # a family that never changed overlaps with nothing
        overlap = np.nan_to_num(np.corrcoef(table, rowvar=False), nan=0.0)
    np.fill_diagonal(overlap, 1.0)
    # Entropy of the correlation matrix's eigenvalues: 1 when all say the same, the count when all differ.
    share = np.clip(np.linalg.eigvalsh(overlap), 1e-12, None)
    share = share / share.sum()
    independent = float(np.exp(-(share * np.log(share)).sum()))
    average = float(np.mean(list(votes.values())))
    agreement = float(np.mean([np.sign(v) == np.sign(average) for v in votes.values()]))
    way = side_word(average)
    return AgentOutput(
        (
            f"The {len(votes)} families do not agree on a direction."
            if way == "neither way"
            else f"{percent(agreement, 0)} of {len(votes)} families point {way}."
        )
        + f" After removing overlap they are worth {independent:.1f} separate votes.",
        {"votes": votes, "agreement": agreement, "independent_votes": independent},
        stance=average,
        confidence=min(1.0, agreement * independent / 5),
    )


#: How a sentence names each signal.
_SIGNALS = {
    "above_200_average": "a close above the 200-bar average",
    "rsi_below_30": "an RSI below 30",
    "rsi_above_70": "an RSI above 70",
    "new_20_bar_high": "a new 20-bar high",
    "macd_crossing_up": "a MACD that crossed its signal line upwards",
}


class SignalParams(AgentParams):
    signal: Literal["above_200_average", "rsi_below_30", "rsi_above_70", "new_20_bar_high", "macd_crossing_up"] = Field(
        default="above_200_average", description="The signal to test"
    )
    bars_ahead: int = Field(default=10, ge=1, le=60, description="How many bars after the signal are judged")


@B.agent(
    "technical_signal_validation",
    "Signal check",
    purpose="Tests whether a simple chart signal was ever followed by better returns on this instrument.",
    method="Return after each signal minus the usual return, with an interval from resampling blocks of the past",
    params=SignalParams,
    minimum_bars=300,
    outputs={
        "signal": "The tested signal",
        "active_now": "Whether it is on at this moment",
        "cases": "Separate past appearances",
        "average_after": "Average return after the signal",
        "usual": "Average return after any bar",
        "interval": "95% range of the difference",
        "useful": "Whether the whole range is on one side of zero",
    },
    limits=("Costs are not included here; the strategy lab includes them.", "One instrument is one history."),
)
def technical_signal_validation(ctx: AgentContext, params: SignalParams) -> AgentOutput:
    s = ctx.bars(1500)
    c = s.closes
    with np.errstate(invalid="ignore"):
        rsi, histogram = ind.rsi(c), ind.macd(c).histogram
        top = np.concatenate([[np.nan], ind.donchian(s.highs, s.lows, 20).upper[:-1]])
        on = {
            "above_200_average": c > ind.sma(c, 200),
            "rsi_below_30": rsi < 30,
            "rsi_above_70": rsi > 70,
            "new_20_bar_high": c > top,
            "macd_crossing_up": (histogram > 0) & (np.roll(histogram, 1) <= 0),
        }[params.signal]
    ahead = np.full(len(c), np.nan)
    ahead[: -params.bars_ahead] = np.log(c[params.bars_ahead :] / c[: -params.bars_ahead])
    usable = np.isfinite(ahead) & (np.arange(len(c)) >= 200)
    chosen, usual = ahead[usable & on], float(ahead[usable].mean())
    starts = int(np.sum(on[1:] & ~on[:-1] & usable[1:]) + (on[200] and usable[200]))
    data = {"signal": params.signal, "active_now": bool(on[-1]), "cases": starts}
    if len(chosen) < 20 or starts < 5:
        return AgentOutput(
            f"The signal, {_SIGNALS[params.signal]}, appeared only {counted(starts, 'separate time')}, which is too "
            "few to judge it.",
            {**data, "average_after": None, "usual": usual, "interval": None, "useful": False},
        )
    # Differences keep their order, so that resampling blocks keeps overlapping returns together.
    difference = np.where(on[usable], ahead[usable] - usual, np.nan)
    low, high = statistics.bootstrap_interval(
        difference[np.isfinite(difference)], lambda x: float(np.mean(x)), block=params.bars_ahead
    )
    useful = low > 0 or high < 0
    average = float(chosen.mean())
    way = 1 if average > usual else -1
    return AgentOutput(
        f"After {_SIGNALS[params.signal]} the price moved {percent(average, 2)} in {params.bars_ahead} bars, against "
        f"{percent(usual, 2)} normally. "
        f"{'The difference is larger than chance explains.' if useful else 'That can be chance.'}",
        {**data, "average_after": average, "usual": usual, "interval": [low, high], "useful": useful},
        stance=way * 0.6 if useful and on[-1] else 0.0,
        confidence=0.5 if useful and on[-1] else 0.05,
    )
