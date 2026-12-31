"""Direct answers to everyday questions: the price now, the headlines, the paper account, and what can be asked.

They stand before the work of the agents. Every figure comes from the same service as on the pages of the
application, so an answer and a page agree. Nothing here changes anything.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any

from core.contracts.schemas import MarketQuote
from core.contracts.vocabulary import DataClass, DataState, Timeframe
from core.exceptions import ApexError
from core.money import plain
from core.observability import carry
from services.agents.market_facts import ROOTS, asks_hours, day_name, hours_lines, session_line
from services.agents.platform import PlatformData
from services.agents.tools import counted, number
from services.market_data.pulse import reading
from services.markets.compliance import effective_support
from services.markets.instruments import (
    Instrument,
    MarketCategory,
    SupportState,
    find_instrument,
    front_contract,
    get_instrument,
)

#: Funds on the NSE that hold the same metal. The future that follows it is found by its root.
_METAL_FUNDS = {"XAUUSD": "GOLDBEES.NS", "GC": "GOLDBEES.NS", "XAGUSD": "SILVERBEES.NS"}
#: Funds on the NSE that follow an index, which cannot be bought itself.
_FUNDS = {
    "NIFTY50": "NIFTYBEES.NS", "BANKNIFTY": "BANKBEES.NS", "SENSEX": "SENSEXIETF.NS", "NDX": "MON100.NS",
}  # fmt: skip
_MARKETS = (
    (re.compile(r"\bcrypto\w*|\bcoins?\b"), ("BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD")),
    (re.compile(r"\bforex\b|\bcurrenc\w+|\bfx\b"), ("USDINR", "EURUSD", "GBPUSD", "USDJPY")),
    (re.compile(r""), ("NIFTY50", "SENSEX", "BANKNIFTY", "USDINR", "BTCUSD")),
)
_MOVERS = re.compile(
    r"\b(?:gainers?|losers?|movers?|performers?)\b|\b(?:which|what) (?:\w+ )?(?:shares?|stocks?|coins?)\b"
)
_FALLERS = re.compile(r"\b(?:losers?|worst|down|fall\w*|lost|losing|weak\w*)\b")
_DAILY = (DataClass.END_OF_DAY, DataClass.HISTORICAL_FILE)


# The price ------------------------------------------------------------------------------------------------


def _age(seconds: float) -> str:
    for size, word in ((86_400, "day"), (3_600, "hour"), (60, "minute")):
        if seconds >= size:
            return f"{counted(int(seconds // size), word)} ago"
    return "just now"


def _worth(item: Instrument, quote: MarketQuote, value: float) -> str:
    unit = "" if item.quantity_unit == "index points" else f" {quote.currency or item.quote_currency}"
    return f"{number(value, item.precision)}{unit}"


def _change(item: Instrument, seen: Mapping[str, Any]) -> str:
    change, share = seen["change"], seen["change_pct"]
    if change is None or share is None:
        return ""
    if round(change, item.precision) == 0:
        return ", unchanged from the previous close"
    way = "up" if change > 0 else "down"
    return (
        f", {way} {number(abs(change), item.precision)} ({number(abs(share))}%) from the previous close of "
        f"{number(seen['previous_close'], item.precision)}"
    )


def _seen(data: PlatformData, item: Instrument, quote: MarketQuote) -> dict[str, Any]:
    try:
        # As many bars as the agents ask for, so that both look at one download.
        bars = data.bars(item.symbol, Timeframe.D1, 600)
    except ApexError:
        bars = None
    return reading(item, quote, bars)


def price_line(data: PlatformData, symbol: str) -> str | None:
    """The price now and how far it is from the previous close. ``None`` when no source has a price."""
    item = get_instrument(symbol)
    try:
        quote = data.quote(item.symbol)
    except ApexError:
        return None
    last = quote.last if quote.last is not None else quote.mid
    who, worth, change = (
        f"{item.symbol} ({item.name})",
        _worth(item, quote, last),
        _change(item, _seen(data, item, quote)),
    )
    age = max(0.0, (data.platform.clock() - quote.timestamp).total_seconds())
    if quote.state is DataState.SIMULATED:
        return f"{who} is at {worth}{change}. This is a made-up practice price."
    if quote.doubt is not None:
        return f"The newest price of {who} is {worth}, but it is not confirmed yet: {quote.doubt}"
    if quote.is_stale:
        return f"The last known price of {who} is {worth}, from {_age(age)}{change}."
    if quote.session_open is False:
        return f"{who} last traded at {worth}{change}. Its market is closed now."
    if quote.data_class in _DAILY:
        day = quote.timestamp.astimezone(item.calendar.tz).date()
        return f"{who} is at {worth}{change}. This is a daily price, of {day_name(day)}."
    return f"{who} is at {worth}{change}." + (f" The price is from {_age(age)}." if age >= 90 else "")


def nearby(symbol: str, today: date) -> str:
    """What has a price here and follows the same thing, as a suggestion and never as a substitute."""
    root, fund = ROOTS.get(symbol), _METAL_FUNDS.get(symbol)
    future = front_contract(root, today) if root else None
    known = [i for i in (future, find_instrument(fund) if fund and future else None) if i is not None]
    if not known:
        return ""
    return (
        f" You can ask about {' or '.join(f'{i.symbol} ({i.name})' for i in known)} instead. "
        f"{'They follow' if len(known) > 1 else 'It follows'} the price in rupees, so the dollar moves it too."
    )


def not_tradable(data: PlatformData, symbol: str) -> str | None:
    """Why no paper order for an instrument is accepted, and which fund follows the same thing."""
    item = get_instrument(symbol)
    if effective_support(item, data.platform.settings.jurisdiction) is SupportState.PAPER:
        return None
    if item.category is MarketCategory.INDICES:
        why = f"{item.symbol} is an index. It is a figure and cannot be bought."
    elif item.quantity_unit == "contracts":
        why = f"{item.symbol} is a contract. It can be looked at and back-tested, and orders for it are not accepted."
    else:
        why = f"Orders for {item.symbol} are not accepted here. It can only be looked at."
    fund = find_instrument(_FUNDS.get(item.underlying or item.symbol, ""))
    return why if fund is None else f"{why} The fund {fund.symbol} ({fund.name}) follows it and can be bought on paper."


def _beside(data: PlatformData, symbol: str) -> str:
    item = get_instrument(symbol)
    try:
        quote = data.quote(symbol)
    except ApexError as exc:
        return f"- {item.symbol}: no price. {exc.message.removeprefix(f'No price for {item.symbol}. ')}"
    seen, last = _seen(data, item, quote), quote.last if quote.last is not None else quote.mid
    spans = (
        ("today", seen["change_pct"]),
        ("in one month", seen["returns_pct"].get("month")),
        ("in one year", seen["returns_pct"].get("year")),
    )
    parts = [f"{share:+.2f}% {name}" for name, share in spans if share is not None]
    swing = seen["volatility_pct"]
    if swing is not None:
        parts.append(f"swings of {number(swing, 0)}% a year")
    return f"- {item.symbol} ({item.name}): {', '.join([_worth(item, quote, last), *parts])}"


def side_by_side(data: PlatformData, symbols: list[str]) -> list[str]:
    """The same figures for each instrument that a question names."""
    chosen = symbols[:5]
    with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
        rows = list(pool.map(carry(lambda symbol: _beside(data, symbol)), chosen))
    return ["Side by side:", *rows, "None of this says which one will do better from here."]


# The markets of today --------------------------------------------------------------------------------------


def _short(data: PlatformData, symbol: str) -> tuple[str, bool]:
    item = get_instrument(symbol)
    try:
        quote = data.quote(symbol)
    except ApexError as exc:
        return f"- {item.name}: no price. {exc.message.removeprefix(f'No price for {item.symbol}. ')}", False
    last = quote.last if quote.last is not None else quote.mid
    seen = _seen(data, item, quote)
    share = seen["change_pct"]
    moved = "" if share is None else ", unchanged" if round(share, 2) == 0 else (
        f", {'up' if share > 0 else 'down'} {number(abs(share))}%"
    )  # fmt: skip
    note = " (not confirmed)" if quote.doubt else " (last known price)" if quote.is_stale else ""
    return f"- {item.name}: {_worth(item, quote, last)}{moved}{note}", True


def _movers(data: PlatformData, *, falling: bool) -> tuple[list[str], bool | None]:
    """The instruments that this person watches, by their change. Nothing here knows every share of a day."""
    symbols = data.platform.accounts.preferences(data.caller.user_id)["watchlist"][:20]

    def one(symbol: str) -> tuple[float | None, str]:
        try:
            quote = data.quote(symbol)
        except ApexError:
            return None, symbol
        return _seen(data, get_instrument(symbol), quote)["change_pct"], _short(data, symbol)[0]

    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(carry(one), symbols))
    known = sorted(((share, text) for share, text in rows if share is not None), reverse=not falling)
    lines = [
        "I have no list of all winners and losers of the day; the exchange publishes one. This is your watchlist, "
        f"{'the weakest' if falling else 'the strongest'} first:",
        *(text for _, text in known),
    ]
    without = [text for share, text in rows if share is None]
    if without:
        lines.append(f"No change is known for {', '.join(w.removeprefix('- ') for w in without)}.")
    return lines, not data.simulated if known else None


def market_lines(data: PlatformData, question: str) -> tuple[list[str], bool | None]:
    """The best-known prices of the market that is asked about, and whether they are real. ``None`` without any.

    A question about the hours or the holidays gets those, and no prices.
    """
    if asks_hours(question):
        return hours_lines(data.platform.clock(), question), None
    text = question.lower()
    if _MOVERS.search(text):
        return _movers(data, falling=_FALLERS.search(text) is not None)
    symbols = next(names for form, names in _MARKETS if form.search(text))
    with ThreadPoolExecutor(max_workers=len(symbols)) as pool:
        rows = list(pool.map(carry(lambda symbol: _short(data, symbol)), symbols))
    lines = [session_line(data.platform.clock())] if "NIFTY50" in symbols else []
    real = not data.simulated if any(ok for _, ok in rows) else None
    return [*lines, "Now, against the previous close:", *(text for text, _ in rows)], real


# News --------------------------------------------------------------------------------------------------------


def _when(row: Mapping[str, Any]) -> datetime:
    at = row["time"]
    return at if isinstance(at, datetime) else datetime.fromisoformat(at)


def _headline(row: Mapping[str, Any], now: datetime) -> str:
    """A quotation with its publisher. The words are somebody else's."""
    title = row["title"] if len(row["title"]) <= 160 else f"{row['title'][:157]}..."
    day = row.get("day")
    when = day_name(date.fromisoformat(day)) if day else _age((now - _when(row)).total_seconds())
    return f"- {title} ({row['source']}, {when}{', doubtful' if row.get('doubt') else ''})"


def _dates(rows: Iterable[Mapping[str, Any]], now: datetime, most: int) -> list[str]:
    ahead = sorted((r for r in rows if _when(r) > now), key=_when)
    chosen = sorted(
        [*[r for r in ahead if r["impact"] == "high"], *[r for r in ahead if r["impact"] != "high"]][:most], key=_when
    )
    if not chosen:
        return []
    return ["Dates ahead:", *(
        f"- {day_name(date.fromisoformat(r['day']) if r.get('day') else _when(r).date())}: {r['title']} ({r['source']})"
        for r in chosen
    )]  # fmt: skip


#: Offices whose own reports are read, as people call them.
_OFFICES = (
    (re.compile(r"\brbi\b|\breserve bank of india\b"), "Reserve Bank of India"),
    (re.compile(r"\bsebi\b|\bsecurities and exchange board\b"), "Securities and Exchange Board of India"),
    (re.compile(r"\bfed\b(?! up)|\bfederal reserve\b|\bfomc\b"), "Federal Reserve Board"),
    (re.compile(r"\becb\b|\beuropean central bank\b"), "European Central Bank"),
    (re.compile(r"\bbank of england\b|\bboe\b"), "Bank of England"),
    (re.compile(r"\bbureau of economic analysis\b|\bbea\b"), "US Bureau of Economic Analysis"),
)


_WHEN = re.compile(r"\bwhen\b|\bnext\b|\bdates?\b|\bcalendar\b|\bevents?\b|\bupcoming\b|\bschedule\b")


def _of_office(data: PlatformData, office: str, *, dates_first: bool) -> list[str]:
    """Everything that one office published lately, the everyday notices too, because it was asked for by name."""
    now = data.platform.clock()
    rows = data.platform.news.current(data.caller.user_id, ahead=timedelta(days=100))
    rows = [r for r in rows if r["source"] == office]
    news = [r for r in rows if r["kind"] == "news" and r["time"] <= now]
    weighty = [r for r in news if r["impact"] != "low"]
    shown = [*weighty, *(r for r in news if r["impact"] == "low")][: 3 if dates_first else 6]
    if not shown:
        lines = [f"No report of the {office} from the last week is here. The News page shows which sources are in use."]
    else:
        lines = [
            f"The newest reports of the {office}{', the weighty ones first' if 0 < len(weighty) < len(shown) else ''}:",
            *(_headline(r, now) for r in shown),
        ]
    dates = _dates((r for r in rows if r["kind"] == "event"), now, 3)
    if dates_first and not dates:
        dates = [f"No date of the {office} in the next 100 days is known here. Its own page has its calendar."]
    return [*dates, *lines] if dates_first else [*lines, *dates]


def headlines(data: PlatformData, question: str = "", most: int = 6) -> list[str]:
    """What the sources in use reported lately, without the everyday notices, and the next important dates."""
    dates_first = _WHEN.search(question.lower()) is not None
    office = next((name for form, name in _OFFICES if form.search(question.lower())), None)
    if office is not None:
        return _of_office(data, office, dates_first=dates_first)
    now = data.platform.clock()
    rows = data.platform.news.current(data.caller.user_id)
    news = [
        r for r in rows
        if r["kind"] == "news" and r["time"] <= now and (r["impact"] != "low" or r["nature"] == "entered")
    ]  # fmt: skip
    lines = ["The newest reports that matter:", *(_headline(r, now) for r in news[:most])] if news else [
        "The sources in use reported nothing of weight in the last week."
    ]  # fmt: skip
    dates = _dates((r for r in rows if r["kind"] == "event"), now, 6 if dates_first else 4)
    return [*dates, *lines] if dates_first else [*lines, *dates]


def reports(data: PlatformData, symbol: str, *, why: bool) -> list[str]:
    """What was reported about one instrument, and what else bears on it."""
    item, now = get_instrument(symbol), data.platform.clock()
    found = data.news(symbol)
    names = {n for n in (item.symbol, item.symbol.split(".")[0], item.base_currency, item.underlying) if n}
    own = [r for r in found["news"] if names & set(r["affects"])]
    around = [r for r in found["news"] if r not in own and r["impact"] != "low"]
    lines = ["Nobody can prove why a price moved. This is what was reported."] if why else []
    if own:
        lines += [f"About {item.symbol}, newest first:", *(_headline(r, now) for r in own[:6])]
    else:
        missing = data.platform.news.missing_connection(data.caller.user_id, item)
        lines.append(
            f"The sources in use have no report about {item.symbol} from the last week."
            f"{f' {missing}' if missing else ''}"
        )
    if around:
        lines += ["What else bears on it:", *(_headline(r, now) for r in around[:3])]
    return [*lines, *_dates(found["events"], now, 3)]


# The paper account --------------------------------------------------------------------------------------------


def _moved(value: float | None, currency: str) -> str:
    if value is None:
        return "result unknown"
    if value == 0:
        return "no gain and no loss"
    return f"{'up' if value > 0 else 'down'} {number(abs(value))} {currency}"


def _newest_order(data: PlatformData) -> str:
    """What became of the order that was sent last."""
    row = next(iter(data.account.orders()), None)
    if row is None:
        return "You have sent no paper order yet."
    what = f"{row['side'].lower()} {plain(row['initial_quantity'] or row['quantity_lots'])} {row['instrument']}"
    age = _age((data.platform.clock() - datetime.fromisoformat(row["created_at"])).total_seconds())
    price = f" at {number(row['fill_price'])}" if row["fill_price"] is not None else ""
    became = {
        "PENDING": "it waits for its price", "FILLED": f"it was filled{price}, and the position is open",
        "CLOSED": f"it was filled{price}, and the position is closed again",
        "REJECTED": f"it was refused. {row['rejection_reason'] or ''}".strip(), "CANCELLED": "it was cancelled",
    }.get(row["status"], f"its state is {row['status'].lower()}")  # fmt: skip
    return f"Your newest order, {what}, was sent {age}: {became.rstrip('.')}."


def _win_rate(won: int, count: int) -> str:
    if not count:
        return "There is no win rate yet, because no trade is closed."
    few = "" if count >= 30 else " That is too few trades to say anything about the next one."
    share = number(100.0 * won / count, 0)
    return f"Your win rate is {share}%: {won} of {counted(count, 'closed trade')} ended with a profit.{few}"


def account_lines(data: PlatformData, question: str = "") -> tuple[list[str], bool | None]:
    """The worth of the paper account, its positions, what the closed trades brought, and the newest order. A question
    about orders or about the win rate gets that line first.

    Then whether the prices in it are real, or ``None`` when nothing is held.
    """
    book = data.account.portfolio()
    currency, start = str(book["currency"]), float(book["starting_balance"])
    if book["equity"] is None:
        lines = [
            f"The worth of your paper account cannot be worked out now, because there is no price for "
            f"{', '.join(book['unpriced_symbols'])}. Its cash is {number(book['balance'])} {currency}."
        ]
    else:
        result = float(book["equity"]) - start
        share = f" ({number(abs(100.0 * result / start))}%)" if start > 0 and result else ""
        today = f" Today: {_moved(book['daily_pnl'], currency)}." if book["daily_pnl"] is not None else ""
        lines = [
            f"Your paper account is worth {number(book['equity'])} {currency}: {_moved(result, currency)}{share} since "
            f"it started with {number(start)} {currency}.{today} It holds practice money only."
        ]
    held = book["positions"]
    for row in held[:8]:
        side = "bought" if row["side"] == "BUY" else "sold short"
        now = f"now {number(row['current_price'])}, {_moved(row['unrealized_pnl'], currency)}" if (
            row["current_price"] is not None
        ) else "no price now"  # fmt: skip
        lines.append(
            f"- {row['instrument']}: {side} {plain(row['quantity_lots'])} at {number(row['fill_price'])}, {now}"
        )
    if len(held) > 8:
        lines.append(f"- and {counted(len(held) - 8, 'more position')}")
    if not held:
        lines.append("No position is open.")
    waiting = len(book["pending_orders"])
    if waiting:
        lines.append(f"{counted(waiting, 'order')} {'waits' if waiting == 1 else 'wait'} for a price.")
    closed = data.account.analytics()
    count, won = closed["total_closed_trades"], closed["winning_trades"]
    if count:
        lines.append(
            f"{counted(count, 'closed trade')}, {won} of them with a profit: "
            f"{_moved(closed['net_result'], str(closed['currency']))} after charges."
        )
    lines.append(_newest_order(data))
    if re.search(r"\borders?\b", question.lower()):
        lines.insert(0, lines.pop())
    elif re.search(r"\bwin(?:ning)? rate\b", question.lower()):
        lines.insert(0, _win_rate(won, count))
    return lines, DataClass.SIMULATED.value not in book["data_classes"] if held else None
