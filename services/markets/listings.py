"""Every share, fund, trust, index, and future on NSE, BSE, and MCX, with what a contract is and when it ends.

Upstox publishes one file for each exchange every morning, for the users of its interface and without a key. It is read
only after the owner confirmed an Upstox account for private use, like the prices from the same source. Options are left
out: there are about fifty thousand, and their prices need a signed-in connection.

An instrument that disappears from the list, because it expired or was delisted, is kept and marked, so that old records
can still be read.
"""

from __future__ import annotations

import json
import re
import time
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, insert, select, update

from core.contracts.schemas import MarketClass
from core.exceptions import ApexError, ConflictError
from infrastructure.database.models import ListingRecord
from infrastructure.database.session import DatabaseManager
from services.markets.instruments import (
    Instrument,
    MarketCategory,
    SupportState,
    all_instruments,
    bse_share,
    nse_share,
    use_listed,
)

HOST = "assets.upstox.com"
FILES = {"XNSE": "NSE", "XBOM": "BSE", "XMCX": "MCX"}
#: A list with fewer lines than this is broken, and the one in use is kept.
_FEWEST = {"XNSE": 2_000, "XBOM": 2_000, "XMCX": 20}
_MOST_BYTES = 200_000_000
_BATCH = 1_000
_IST = ZoneInfo("Asia/Kolkata")
SOURCE = "upstox_instrument_list"


class Kind(StrEnum):
    SHARE = "share"
    SMALL_COMPANY = "sme_share"
    FUND = "fund"
    TRUST = "trust"
    INDEX = "index"
    FUTURE = "future"


#: Exchange series that hold shares, funds, and trusts. Bonds, bills, and rights are left out.
_SERIES: dict[str, dict[str, Kind]] = {
    "NSE_EQ": {
        "EQ": Kind.SHARE, "BE": Kind.SHARE, "BZ": Kind.SHARE, "SM": Kind.SMALL_COMPANY, "ST": Kind.SMALL_COMPANY,
        "SZ": Kind.SMALL_COMPANY, "IV": Kind.TRUST, "RR": Kind.TRUST,
    },
    "BSE_EQ": {
        "A": Kind.SHARE, "B": Kind.SHARE, "X": Kind.SHARE, "XT": Kind.SHARE, "T": Kind.SHARE, "Z": Kind.SHARE,
        "ZP": Kind.SHARE, "P": Kind.SHARE, "E": Kind.FUND, "IF": Kind.TRUST, "M": Kind.SMALL_COMPANY,
        "MT": Kind.SMALL_COMPANY, "MS": Kind.SMALL_COMPANY, "TS": Kind.SMALL_COMPANY,
    },
}  # fmt: skip
#: Series in which a share must be delivered, so that buying and selling on one day do not cancel out.
_DELIVERY_ONLY = {"BE", "BZ", "ST", "SZ", "T", "XT", "Z", "ZP", "MT", "TS"}
#: Our symbols for what a future follows, where they differ from the exchange's.
_UNDERLYING = {"NIFTY": "NIFTY50", "BANKNIFTY": "BANKNIFTY", "INDIA VIX": "INDIAVIX", "SENSEX": "SENSEX"}
_ENERGY = {"CRUDEOIL", "CRUDEOILM", "NATURALGAS", "NATGASMINI", "NATGASLITE", "ELECDMBL"}
#: Farm goods, on which no commodity transaction tax is due.
_FARM = {"CARDAMOM", "COTTON", "COTTONOIL", "KAPAS", "MENTHAOIL", "SUNOIL"}


@dataclass(frozen=True, slots=True)
class Listing:
    symbol: str
    kind: Kind
    name: str
    exchange: str
    segment: str
    key: str
    isin: str | None = None
    series: str = ""
    lot: float = 1.0
    size: float = 1.0
    tick: float = 0.01
    expiry: date | None = None
    underlying: str | None = None
    unit: str = ""
    active: bool = True

    def instrument(self) -> Instrument:
        if self.kind is Kind.INDEX:
            return self._index()
        if self.kind is Kind.FUTURE:
            return self._future()
        build = nse_share if self.exchange == "XNSE" else bse_share
        share = build(self.symbol.rsplit(".", 1)[0], self.name, self.isin)
        notes = list(share.notes)
        if self.kind is Kind.FUND:
            share = replace(share, market=MarketClass.ETFS, cost_model="india_fund")
            notes.append("A fund that follows an index, a metal, or bonds. Its price can differ from what it follows.")
        if self.kind is Kind.TRUST:
            notes.append("A trust that owns roads, power lines, or buildings and pays out most of its income.")
        if self.kind is Kind.SMALL_COMPANY:
            share = replace(share, lot_step=self.lot, min_quantity=self.lot)
            notes.append(f"Listed in the section for small companies. It trades in lots of {self.lot:g} shares.")
        if self.series in _DELIVERY_ONLY:
            notes.append(f"Series {self.series}: every purchase must be taken into the depository. No same-day trades.")
        return replace(
            share, provider_symbols={"upstox": self.key}, series=self.series or None,
            notes=(*notes, *self._gone("It is no longer in the exchange's list.")),
        )  # fmt: skip

    def _gone(self, words: str) -> tuple[str, ...]:
        return () if self.active else (words,)

    def _index(self) -> Instrument:
        return Instrument(
            symbol=self.symbol, name=self.name, category=MarketCategory.INDICES, market=MarketClass.INDICES,
            quote_currency="INR", calendar_id=self.exchange, tick_size=0.05, quantity_unit="index points",
            typical_spread=0.0, support=SupportState.DATA_ONLY, provider_symbols={"upstox": self.key},
            notes=("An index is a benchmark and cannot be bought directly.", *self._gone("It is no longer published.")),
        )  # fmt: skip

    def _future(self) -> Instrument:
        category, market, calendar, model, leverage = MarketCategory.FUTURES, MarketClass.INDICES, "XNSE", "", 5.0
        model = "india_futures"
        base = (self.underlying or "").rsplit(".", 1)[0]
        if self.segment == "NCD_FO":
            market, calendar, model, leverage = MarketClass.FOREX, "XNCD", "india_currency_futures", 20.0
        elif self.segment == "MCX_FO":
            market, calendar = MarketClass.COMMODITIES, "XMCX"
            model = "india_farm_futures" if base in _FARM else "india_commodity_futures"
            category = MarketCategory.ENERGY if base in _ENERGY else MarketCategory.COMMODITIES
            leverage = 3.0 if base in _ENERGY else 8.0
        elif self.segment == "BSE_FO":
            calendar = "XBOM"
        if self.segment in ("NSE_FO", "BSE_FO") and self.underlying and self.underlying.endswith((".NS", ".BO")):
            market, leverage = MarketClass.STOCKS, 4.0
        return Instrument(
            symbol=self.symbol, name=self.name, category=category, market=market, quote_currency="INR",
            calendar_id=calendar, exchange=_VENUE[self.segment], contract_size=self.size, tick_size=self.tick,
            precision=max(2, _decimals(self.tick)), quantity_unit="contracts", max_quantity=100.0,
            typical_spread=2 * self.tick, max_leverage=leverage, support=SupportState.RESEARCH_ONLY,
            provider_symbols={"upstox": self.key}, cost_model=model, expiry=self.expiry, underlying=self.underlying,
            notes=(
                f"One contract is {self.size:g} times the price{f', quoted for {self.unit}' if self.unit else ''}.",
                *self._gone("This contract has expired."),
            ),
        )  # fmt: skip


_VENUE = {"NSE_FO": "NFO", "BSE_FO": "BFO", "NCD_FO": "CDS", "MCX_FO": "MCX"}


def _decimals(step: float) -> int:
    text = f"{step:.6f}".rstrip("0")
    return len(text.split(".")[1])


# Reading a file -------------------------------------------------------------------------------------------


_GAP = re.compile(r"[\s,]*")
_KEEP = {"AND", "THE", "OF", "FOR", "IN", "LTD", "LIMITED", "CO", "CORP", "INC", "AUTO", "TECH", "BANK", "OIL", "GAS"}
_UNITS = {"KGS": "1 kg", "GRMS": "10 g", "BBL": "a barrel", "mmBtu": "a million BTU", "MT": "a tonne", "MWH": "1 MWh"}


def _tidy(name: str) -> str:
    """``RELIANCE INDUSTRIES LTD.`` as people write it. Short words may be initials and stay as they are."""
    if name != name.upper():
        return name.strip()
    words = name.replace("LIMITED", "LTD").split()
    return " ".join(w.capitalize() if len(w) > 3 or w.strip(".") in _KEEP else w for w in words).rstrip(".")


def _objects(text: str) -> Iterator[dict[str, Any]]:
    """One entry after another, so that a file of 80,000 never stands in memory as objects."""
    decoder = json.JSONDecoder()
    at = text.index("[") + 1
    while True:
        gap = _GAP.match(text, at)
        at = gap.end() if gap else at
        if at >= len(text) or text[at] == "]":
            return
        item, at = decoder.raw_decode(text, at)
        if isinstance(item, dict):
            yield item


def _day(milliseconds: Any) -> date:
    return datetime.fromtimestamp(float(milliseconds) / 1_000.0, UTC).astimezone(_IST).date()


def _title(item: Mapping[str, Any], root: str, segment: str) -> str:
    return f"{root[:3]}/{root[3:]}" if segment == "NCD_FO" and len(root) == 6 else _tidy(str(item.get("name") or root))


def _read(item: Mapping[str, Any], exchange: str) -> Listing | None:
    segment, series = str(item.get("segment", "")), str(item.get("instrument_type", ""))
    code, key = str(item.get("trading_symbol", "")).strip().upper(), str(item.get("instrument_key", ""))
    if not code or not key:
        return None
    tick = max(float(item.get("tick_size") or 1.0) / 100.0, 1e-6)
    if segment in ("NSE_INDEX", "BSE_INDEX"):
        symbol = "-".join(code.replace("&", "AND").split()) + ".IX"
        return Listing(symbol, Kind.INDEX, _tidy(str(item.get("name") or code)), exchange, segment, key)
    if series == "FUT" and segment in _VENUE:
        root = str(item.get("underlying_symbol") or "").strip().upper()
        expiry, lot, times = _day(item["expiry"]), float(item["lot_size"]), float(item.get("qty_multiplier") or 1.0)
        suffix = {"MCX_FO": "MCX", "BSE_FO": "BFUT"}.get(segment, "FUT")
        by_isin = "|IN" in str(item.get("underlying_key") or "")
        share = f"{root}.{'NS' if exchange == 'XNSE' else 'BO'}"
        index = _UNDERLYING.get(root) or "-".join(root.split()) + ".IX"
        plain = segment in ("NCD_FO", "MCX_FO")
        unit = str(item.get("price_quote_unit") or "")
        return Listing(
            f"{'-'.join(root.split())}-{expiry:%d%b%y}.{suffix}".upper(), Kind.FUTURE,
            f"{_title(item, root, segment)} futures, {expiry.day} {expiry:%b %Y}", exchange, segment, key,
            lot=lot, size=times if plain else lot * times, tick=tick, expiry=expiry,
            underlying=root if plain else share if by_isin else index,
            unit=_UNITS.get(unit, "") if root not in ("SILVER100",) else "",
        )  # fmt: skip
    kind = _SERIES.get(segment, {}).get(series)
    isin = str(item.get("isin") or "")
    if kind is None or not isin.startswith("IN"):
        return None
    if isin.startswith("INF"):
        kind = Kind.FUND
    name = str(item.get("short_name") or "")
    if not name or name.upper() == code:
        name = str(item.get("name") or code)
    return Listing(
        f"{code}.{'NS' if exchange == 'XNSE' else 'BO'}", kind, _tidy(name), exchange, segment, key, isin, series,
        lot=max(1.0, float(item.get("lot_size") or 1.0)), tick=tick,
    )  # fmt: skip


def read_listings(packed: bytes, exchange: str) -> list[Listing]:
    """The entries of one exchange's file that this application can use."""
    reader = zlib.decompressobj(wbits=31)
    text = reader.decompress(packed, _MOST_BYTES)
    if reader.unconsumed_tail or not reader.eof:
        raise ApexError("The instrument list is damaged or far too large, so it was not read.")
    own = {i.provider_symbols.get("upstox") for i in all_instruments()}
    found: dict[str, Listing] = {}
    long_names: dict[str, str] = {}
    for item in _objects(text.decode("utf-8")):
        listing = _read(item, exchange)
        # Bonds and shares can share a code. The first one that is a share stays.
        if listing is None or listing.symbol in found or len(listing.symbol) > 32:
            continue
        if listing.kind is Kind.INDEX and listing.key in own:
            continue
        found[listing.symbol] = listing
        if listing.isin:
            long_names[listing.symbol] = _tidy(str(item.get("name") or listing.name))
    # Two companies can share a short name, for example after one was divided. Then the long names tell them apart.
    shared = Counter(row.name for row in found.values())
    return [replace(r, name=long_names[s]) if shared[r.name] > 1 and s in long_names else r for s, r in found.items()]


# The book -------------------------------------------------------------------------------------------------


class ListingBook:
    """Keeps the list in the database and lends it to the whole application."""

    def __init__(
        self, db: DatabaseManager, *, allowed: bool, clock: Callable[[], datetime], timeout: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:  # fmt: skip
        self._db, self.allowed, self._clock = db, allowed, clock
        self._timeout, self._client = timeout, client
        self._rows: dict[str, Listing] = {}
        self._read_at: datetime | None = None
        self._looked = time.monotonic()

    def load(self) -> int:
        columns = [getattr(ListingRecord, name) for name in Listing.__slots__]
        with self._db.read_session() as db:
            rows = db.execute(select(*columns)).all()
            self._read_at = db.execute(select(func.max(ListingRecord.seen_at))).scalar_one_or_none()
        self._rows = {r[0]: Listing(r[0], Kind(r[1]), *r[2:]) for r in rows}
        use_listed(self._rows)
        return len(rows)

    def fresh(self) -> None:
        """Take over a list that another process of this application has read."""
        now = time.monotonic()
        if now - self._looked < 600.0:
            return
        self._looked = now
        with self._db.read_session() as db:
            newest = db.execute(select(func.max(ListingRecord.seen_at))).scalar_one_or_none()
        if newest is not None and newest != self._read_at:
            self.load()

    def close(self) -> None:
        use_listed({})

    def _download(self, exchange: str) -> bytes:
        url = f"https://{HOST}/market-quote/instruments/exchange/{FILES[exchange]}.json.gz"
        client = self._client or httpx.Client(timeout=self._timeout, follow_redirects=False)
        try:
            answer = client.get(url)
        except httpx.HTTPError as exc:
            raise ApexError(f"The instrument list could not be reached ({type(exc).__name__}).") from exc
        finally:
            if self._client is None:
                client.close()
        if answer.status_code != 200:
            raise ApexError(f"The instrument list answered with status {answer.status_code}.")
        return answer.content

    def refresh(self, actor: str = "system") -> dict[str, Any]:
        """Fetch the lists of today. An exchange whose list fails keeps the one it had."""
        if not self.allowed:
            raise ConflictError(
                "The list comes from Upstox. Confirm in the start file, or with APEX_UPSTOX_PRIVATE_USE_ACK=true, that "
                "you have an Upstox account and use it privately."
            )
        problems: dict[str, str] = {}
        for exchange in FILES:
            try:
                found = read_listings(self._download(exchange), exchange)
                if len(found) < _FEWEST[exchange]:
                    raise ApexError(f"The list holds only {len(found)} usable entries, so the old one stays.")
            except (ApexError, ValueError, KeyError, zlib.error) as exc:
                problems[FILES[exchange]] = getattr(exc, "message", "") or "The file has another form than expected."
                continue
            self._store(exchange, found)
        if len(problems) == len(FILES):
            raise ApexError(" ".join(dict.fromkeys(problems.values())))
        self.load()
        report = {**self.status(), "problems": problems}
        with self._db.session() as db:
            self._db.append_audit_event(db, "INSTRUMENT_LIST_READ", actor, {"counts": report["counts"]})
        return report

    def _store(self, exchange: str, found: Iterable[Listing]) -> None:
        now = self._clock()
        with self._db.session() as db:
            known = set(db.execute(select(ListingRecord.symbol).where(ListingRecord.exchange == exchange)).scalars())
            db.execute(update(ListingRecord).where(ListingRecord.exchange == exchange).values(active=False))
            rows = [{**{n: getattr(row, n) for n in Listing.__slots__}, "kind": row.kind.value, "seen_at": now}
                    for row in found]  # fmt: skip
            new = [r for r in rows if r["symbol"] not in known]
            old = [r for r in rows if r["symbol"] in known]
            for start in range(0, len(new), _BATCH):
                db.execute(insert(ListingRecord), new[start : start + _BATCH])
            for start in range(0, len(old), _BATCH):
                db.execute(update(ListingRecord), old[start : start + _BATCH])

    def refresh_if_due(self) -> str:
        """The exchanges' lists for a day are complete by seven in the morning in India."""
        if not self.allowed:
            return "not in use"
        now = self._clock().astimezone(_IST)
        due = now.replace(hour=7, minute=0, second=0, microsecond=0)
        due -= timedelta(days=1) if now < due else timedelta()
        if self._read_at is not None and self._read_at >= due:
            return "up to date"
        return f"{self.refresh()['total']} instruments"

    def status(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for row in self._rows.values():
            if row.active:
                counts[row.kind.value] = counts.get(row.kind.value, 0) + 1
        return {
            "allowed": self.allowed, "read_at": self._read_at.isoformat() if self._read_at else None,
            "total": sum(counts.values()), "counts": counts, "source": SOURCE,
        }  # fmt: skip

    def contracts(self, instrument: Instrument) -> list[Instrument]:
        """The futures of an instrument that have not ended, the next to end first."""
        root = instrument.underlying or instrument.symbol
        today = self._clock().astimezone(_IST).date()
        rows = [r for r in self._rows.values() if r.underlying == root and r.expiry is not None and r.expiry >= today]
        return [r.instrument() for r in sorted(rows, key=lambda r: (r.expiry or today, r.symbol)) if r.active]


__all__ = ["FILES", "HOST", "Kind", "Listing", "ListingBook", "read_listings"]
