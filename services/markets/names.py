"""Finds the instruments that a text means: by symbol, official name, or an everyday name such as "Bitcoin".

Only names that can mean one listed instrument are here. "Oil" alone could be the fuel or a company such as Indian
Oil, so it finds nothing: a question back is better than an answer about the wrong thing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from services.markets.instruments import Listed, all_instruments, find_instrument, front_contract, listed

#: Everyday names that are neither a symbol nor an official name.
_EVERYDAY = {
    "nifty": "NIFTY50", "nifty 50": "NIFTY50", "nifty50": "NIFTY50", "nifty index": "NIFTY50",
    "bank nifty": "BANKNIFTY", "nifty bank": "BANKNIFTY", "vix": "INDIAVIX", "bse sensex": "SENSEX",
    "nifty futures": "NIFTYFUT", "nifty options": "NIFTYOPT", "bank nifty futures": "BANKNIFTYFUT",
    "s&p 500": "US500", "s&p500": "US500", "s&p": "US500", "sp500": "US500", "sp 500": "US500", "spx": "US500",
    "nasdaq": "NDX", "nasdaq 100": "NDX", "nasdaq-100": "NDX",
    "sbi": "SBIN.NS", "state bank": "SBIN.NS", "hdfc": "HDFCBANK.NS", "icici": "ICICIBANK.NS",
    "kotak": "KOTAKBANK.NS", "kotak mahindra": "KOTAKBANK.NS", "airtel": "BHARTIARTL.NS", "lt": "LT.NS",
    "l&t": "LT.NS", "larsen": "LT.NS", "larsen and toubro": "LT.NS", "mahindra": "M&M.NS",
    "mahindra and mahindra": "M&M.NS", "maruti suzuki": "MARUTI.NS", "zomato": "ETERNAL.NS",
    "interglobe": "INDIGO.NS", "adani ports": "ADANIPORTS.NS", "tata consultancy": "TCS.NS",
    "dr reddy": "DRREDDY.NS", "dr reddys": "DRREDDY.NS", "dr reddy's": "DRREDDY.NS", "dr. reddy": "DRREDDY.NS",
    "dr. reddy's": "DRREDDY.NS", "divis": "DIVISLAB.NS", "divi's": "DIVISLAB.NS",
    "google": "GOOGL", "facebook": "META", "amazon": "AMZN", "exxon": "XOM", "jp morgan": "JPM", "jpmorgan": "JPM",
    "procter and gamble": "PG", "p&g": "PG", "johnson and johnson": "JNJ", "j&j": "JNJ", "toyota": "7203.T",
    "gold etf": "GLD", "gold futures": "GC", "copper": "HG", "corn": "ZC", "crude": "CL", "crude oil": "CL",
    "wti": "CL", "oil price": "CL", "oil prices": "CL", "price of oil": "CL", "brent": "BZ", "brent crude": "BZ",
    "natural gas": "NG", "mcx crude": "CRUDEOIL.MCX", "mcx crude oil": "CRUDEOIL.MCX",
}  # fmt: skip

#: Words that, right after a name above, make it a different index or company.
_OTHERS = {
    "nifty": "it|auto|pharma|fmcg|metal|realty|media|energy|psu|private|mid|midcap|small|smallcap|next|fin|financial|"
    "infra|consumer|healthcare|commodities|bees|100|200|500",
    "nasdaq": "composite", "sbi": "life|cards?", "hdfc": "life|amc", "icici": "prudential|pru|lombard|securities",
    "reliance": "power|infra|infrastructure|communications?|home|capital", "itc": "hotels?",
    "l&t": "finance|technology|tech", "mahindra": "finance|financial|holidays|logistics|lifespaces?",
}  # fmt: skip

#: Words for a currency, coin, or metal. Two of them in a text make a pair: "euro against the rupee" is EURINR.
_MONEY = {
    "bitcoin": "BTC", "btc": "BTC", "ethereum": "ETH", "ether": "ETH", "eth": "ETH", "solana": "SOL", "sol": "SOL",
    "ripple": "XRP", "xrp": "XRP", "cardano": "ADA", "ada": "ADA", "dogecoin": "DOGE", "doge": "DOGE",
    "tether": "USDT", "tetherus": "USDT", "usdt": "USDT", "gold": "XAU", "xau": "XAU", "silver": "XAG", "xag": "XAG",
    "euro": "EUR", "euros": "EUR", "eur": "EUR", "pound": "GBP", "pounds": "GBP", "sterling": "GBP", "gbp": "GBP",
    "yen": "JPY", "jpy": "JPY", "rupee": "INR", "rupees": "INR", "inr": "INR", "dollar": "USD", "dollars": "USD",
    "usd": "USD", "australian dollar": "AUD", "aussie": "AUD", "aud": "AUD", "canadian dollar": "CAD", "cad": "CAD",
    "swiss franc": "CHF", "chf": "CHF", "new zealand dollar": "NZD", "kiwi": "NZD", "nzd": "NZD",
    "singapore dollar": "SGD", "sgd": "SGD",
}  # fmt: skip
_COINS_AND_METALS = {"BTC", "ETH", "SOL", "XRP", "ADA", "DOGE", "USDT", "XAU", "XAG"}
#: "Rupees" and "dollars" are nearly always an amount or the other side of a price, so they choose nothing alone.
_NEVER_ALONE = {"rupees", "inr", "dollar", "dollars", "usd"}
_AMOUNT = re.compile(r"\d[\d,.]*\s*(?:k|m|lakhs?|crores?|thousand|million)?\s*$")
_NUMBER = r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)"
_PIECES = r"(?:shares?|coins?|units?|lots?)"
#: "buy 2 bitcoin" and "buy 100 shares of Reliance".
_BEFORE = re.compile(rf"{_NUMBER}\s*(?:{_PIECES}\s+(?:of\s+)?(?:the\s+)?)?$")
#: "Reliance, 100 shares".
_ANYWHERE = re.compile(rf"{_NUMBER}\s*{_PIECES}\b")
#: A symbol that is also an ordinary word.
_PLAIN_WORDS = {"event"}


@dataclass(frozen=True)
class _Mention:
    start: int
    word: str
    code: str
    is_amount: bool


def _listed() -> dict[str, str]:
    """Every symbol and official name, in lower case."""
    names: dict[str, str] = {}
    for item in all_instruments():
        symbol = item.symbol.lower()
        for word in (symbol, symbol.split(".")[0]):
            if word not in _PLAIN_WORDS and not word.isdigit():
                names.setdefault(word, item.symbol)
        official = item.name.lower().split(" (")[0]
        if len(official) >= 4:
            names.setdefault(official, item.symbol)
    return names


def _pattern(words: Iterable[str]) -> re.Pattern[str]:
    parts = []
    for word in sorted(words, key=len, reverse=True):
        other = rf"(?!\s+(?:{_OTHERS[word]})\b)" if word in _OTHERS else ""
        parts.append(re.escape(word) + other)
    return re.compile(rf"(?<![a-z0-9&])(?:[a-z0-9&\-]{{1,20}}\.(?:ns|bo)|{'|'.join(parts)})(?![a-z0-9&])")


_NAMES = {**_EVERYDAY, **_listed()}
_WORDS = _pattern({*_NAMES, *_MONEY})


def _pair(first: str, second: str) -> str | None:
    for symbol in (first + second, second + first):
        found = find_instrument(symbol)
        if found is not None:
            return found.symbol
    return None


def _from_money(mentions: list[_Mention], *, amounts: bool) -> Iterator[tuple[int, str]]:
    left = [m for m in mentions if amounts or not m.is_amount]
    while left:
        first = left.pop(0)
        for other in left:
            symbol = _pair(first.code, other.code) if other.code != first.code else None
            if symbol is not None:
                yield first.start, symbol
                left = [m for m in left if m.code not in (first.code, other.code)]
                break
        else:
            if first.word not in _NEVER_ALONE and not first.is_amount:
                symbol = _pair(first.code, "USD")
                if symbol is not None:
                    yield first.start, symbol


#: Capital letters that mean something else in a question about markets, although a share has the same code.
_NOT_SHARES = {
    "ACE", "AGI", "ALL", "ARE", "ASK", "BEST", "BID", "BSE", "BUY", "CAN", "CEO", "DAY", "ETF", "FOR", "FUT", "GDP",
    "GO", "HIGH", "IPO", "KEY", "LOW", "MACD", "MCX", "NEWS", "NOT", "NOW", "NSE", "OPEN", "RBI", "RISK", "RSI",
    "SELL", "SIP", "SMA", "STOP", "THE", "TOP", "UP", "USD", "VWAP", "WHY", "YES",
}  # fmt: skip
_CODE = re.compile(r"(?<![A-Za-z0-9&.\-])[A-Z][A-Z0-9&\-]{2,19}(?![A-Za-z0-9&\-])")
_WORD = re.compile(r"[a-z0-9&'\-]+(?:\.(?!\s|$))?[a-z0-9&'\-]*")
_LEGAL = re.compile(r"\b(?:ltd|limited|co|corp|corporation|company|inc)\b\.?|[.,()]")
_named: tuple[Mapping[str, Listed] | None, dict[str, str]] = (None, {})


def _company_names() -> dict[str, str]:
    """Names of two or more words from NSE's own list. A single word such as "Orient" could mean anything."""
    global _named
    rows = listed()
    if _named[0] is not rows:
        names: dict[str, str] = {}
        twice: set[str] = set()
        for symbol, row in rows.items():
            name = " ".join(_LEGAL.sub(" ", row.name.lower()).split())
            if symbol.endswith(".NS") and row.active and " " in name and len(name) >= 8:
                twice.update({name} if name in names else ())
                names[name] = symbol
        _named = (rows, {name: symbol for name, symbol in names.items() if name not in twice})
    return _named[1]


def _in_lists(text: str) -> list[tuple[int, str]]:
    """Shares that a text names by the exchange's code or by the company's name."""
    if not listed():
        return []
    found = [(m.start(), f"{m.group()}.NS") for m in _CODE.finditer(text) if m.group() not in _NOT_SHARES]
    found = [(start, symbol) for start, symbol in found if symbol in listed()]
    names, words = _company_names(), list(_WORD.finditer(text.lower()))
    taken: set[int] = set()
    for length in (5, 4, 3, 2):
        for i in range(len(words) - length + 1):
            # "State Bank of India" is one company, although "Bank of India" is another.
            symbol = None if i in taken else names.get(" ".join(w.group() for w in words[i : i + length]))
            if symbol is not None:
                found.append((words[i].start(), symbol))
                taken.update(range(i, i + length))
    return found


def _now_traded(symbol: str) -> str:
    """The contract that ends next, where the general name of a future is all that was said."""
    index = {"NIFTYFUT": "NIFTY50", "BANKNIFTYFUT": "BANKNIFTY"}.get(symbol)
    contract = front_contract(index, datetime.now(UTC).date()) if index else None
    return contract.symbol if contract is not None else symbol


def _found(text: str) -> list[tuple[int, str]]:
    """Where each instrument is named, and its symbol."""
    lower = text.lower()
    found: list[tuple[int, str]] = []
    money: list[_Mention] = []
    for match in _WORDS.finditer(lower):
        word, start = match.group(), match.start()
        if word in _MONEY and word not in _NAMES:
            code = _MONEY[word]
            amount = code not in _COINS_AND_METALS and bool(_AMOUNT.search(lower[:start]))
            money.append(_Mention(start, word, code, amount))
        elif word in _NAMES:
            # "CL" is crude oil, but "cl" may be anything.
            if len(word) > 2 or word == "lt" or text[start : start + len(word)].isupper():
                found.append((start, _NAMES[word]))
        else:
            share = find_instrument(word)
            if share is not None:
                found.append((start, share.symbol))
    found += _from_money(money, amounts=False)
    if not found:
        found += _in_lists(text) or _from_money(money, amounts=True)
    return sorted((start, _now_traded(symbol)) for start, symbol in found)


def instruments_in(text: str) -> list[str]:
    """Symbols of the instruments that a text names, in the order it names them."""
    return list(dict.fromkeys(symbol for _, symbol in _found(text)))


def instrument_in(text: str) -> str | None:
    """The first instrument that a text names."""
    return next(iter(instruments_in(text)), None)


def quantity_in(text: str) -> float | None:
    """The number of shares, coins, or units that a text asks for. An amount of money is not one."""
    lower = text.lower()
    places = _found(text)
    number = (_BEFORE.search(lower[: places[0][0]]) if places else None) or _ANYWHERE.search(lower)
    value = float(number.group(1).replace(",", "")) if number else 0.0
    return value if value > 0 else None
