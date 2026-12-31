"""Import price history from files the user already has the right to use.

Two formats are supported: a plain CSV of bars for one symbol, and the exchange "UDiFF" daily file that NSE
and BSE publish for the whole cash market. The platform does not download exchange files itself, because the
NSE website terms prohibit automated collection and any virtual-trading use of that data.
"""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core.contracts.market import Timeframe
from core.exceptions import DataQualityError, InvalidRequestError
from services.market_data.providers.base import RawBars, from_epoch, to_float

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_UNPACKED_BYTES = 80 * 1024 * 1024
MAX_ROWS = 500_000

_ALIASES: dict[str, tuple[str, ...]] = {
    "time": ("timestamp", "datetime", "date", "time", "open_time", "open time", "day"),
    "open": ("open", "o", "open price", "openprice", "opnpric"),
    "high": ("high", "h", "high price", "highprice", "hghpric"),
    "low": ("low", "l", "low price", "lowprice", "lwpric"),
    "close": ("close", "c", "close price", "closeprice", "clspric", "adj close"),
    "volume": ("volume", "v", "vol", "vol.", "shares traded", "total traded quantity", "ttltradgvol", "tick_volume"),
}
_DATE_FORMATS = ("%Y-%m-%d", "%Y%m%d", "%d-%b-%Y", "%d %b %Y", "%Y/%m/%d", "%b %d, %Y")


def unpack(name: str, content: bytes) -> tuple[str, bytes]:
    """Return a CSV's name and bytes, opening a one-file zip if needed, with size limits on both."""
    if len(content) > MAX_FILE_BYTES:
        raise InvalidRequestError(f"The file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.")
    if not content.startswith(b"PK\x03\x04"):
        return name, content
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            members = [m for m in archive.infolist() if not m.is_dir() and m.filename.lower().endswith(".csv")]
            if len(members) != 1:
                raise InvalidRequestError("The zip file must contain exactly one CSV file.")
            member = members[0]
            with archive.open(member) as handle:
                # Read one byte past the limit; the size written in the header cannot be trusted.
                data = handle.read(MAX_UNPACKED_BYTES + 1)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise InvalidRequestError("The zip file is damaged or uses an unsupported format.") from exc
    if len(data) > MAX_UNPACKED_BYTES:
        raise InvalidRequestError("The unpacked file is too large.")
    return member.filename.rsplit("/", 1)[-1], data


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise InvalidRequestError("The file is not text.")  # pragma: no cover - latin-1 decodes any bytes


@dataclass
class _StampParser:
    """Reads timestamps, refusing day and month orders that could be read two ways."""

    timezone: ZoneInfo
    date_format: str | None
    intraday: bool

    def parse(self, raw: str) -> datetime:
        text = raw.strip().strip('"')
        if self.date_format is not None:
            try:
                parsed = datetime.strptime(text, self.date_format)
            except ValueError as exc:
                raise InvalidRequestError(f"'{text[:40]}' does not match the date format given.") from exc
            return self._finish(parsed)
        digits = text.replace(".", "", 1)
        if digits.isdigit() and len(digits) >= 10:
            value = float(text)
            stamp = from_epoch(value / 1000.0 if value > 1e11 else value)
            return stamp if self.intraday else _midnight(stamp.date())
        try:
            return self._finish(datetime.fromisoformat(text.replace("Z", "+00:00")))
        except ValueError:
            pass
        for fmt in _DATE_FORMATS:
            try:
                return self._finish(datetime.strptime(text, fmt))
            except ValueError:
                continue
        raise InvalidRequestError(
            f"The date '{text[:40]}' could be read more than one way. Use YYYY-MM-DD, or give the date format."
        )

    def _finish(self, value: datetime) -> datetime:
        if not self.intraday:
            return _midnight(value.date())
        local = value if value.tzinfo is not None else value.replace(tzinfo=self.timezone)
        return local.astimezone(UTC)


def _midnight(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), tzinfo=UTC)


def parse_ohlcv_csv(
    content: bytes, timeframe: Timeframe, *, timezone: str = "UTC", date_format: str | None = None
) -> RawBars:
    """Bars for one symbol. Column names are matched loosely; time, open, high, low, and close are required."""
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidRequestError(f"Unknown time zone '{timezone[:60]}'.") from exc
    text = _decode(content)
    sample = text[:4096]
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    header = next(reader, None)
    if not header:
        raise InvalidRequestError("The file is empty.")
    names = [h.strip().strip("<>").lower() for h in header]
    columns: dict[str, int] = {}
    for target, aliases in _ALIASES.items():
        for alias in aliases:
            if alias in names:
                columns[target] = names.index(alias)
                break
    lacking = [c for c in ("time", "open", "high", "low", "close") if c not in columns]
    if lacking:
        raise InvalidRequestError(f"The file has no column for: {', '.join(lacking)}.")
    # MetaTrader exports split the date and the time over two columns.
    time_column = names.index("time") if "date" in names and "time" in names else None
    if time_column is not None:
        columns["time"] = names.index("date")

    parser = _StampParser(zone, date_format, timeframe.is_intraday)
    bars = RawBars()
    for number, row in enumerate(reader, start=2):
        if not any(cell.strip() for cell in row):
            continue
        if len(bars) >= MAX_ROWS:
            raise InvalidRequestError(f"The file has more than {MAX_ROWS:,} rows.")
        if len(row) < len(header):
            raise InvalidRequestError(f"Row {number} has fewer columns than the header.")
        stamp_text = row[columns["time"]]
        if time_column is not None:
            stamp_text = f"{stamp_text.strip().replace('.', '-')} {row[time_column].strip()}"

        def cell(name: str, source: list[str] = row) -> float:
            return to_float(source[columns[name]].replace(",", "").strip()) if name in columns else 0.0

        volume = cell("volume")
        bars.add(
            parser.parse(stamp_text),
            cell("open"),
            cell("high"),
            cell("low"),
            cell("close"),
            volume if volume == volume else 0.0,
        )
    if not len(bars):
        raise InvalidRequestError("The file has a header but no rows.")
    return bars


@dataclass(frozen=True)
class DailyRow:
    """One security from an exchange daily file."""

    symbol: str
    name: str
    isin: str
    exchange: str
    series: str
    day: date
    open: float
    high: float
    low: float
    close: float
    previous_close: float
    volume: float
    turnover: float
    trades: float


@dataclass
class DailyFile:
    exchange: str
    day: date
    rows: list[DailyRow] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)


#: Ordinary shares, trade-to-trade shares, and exchange-traded funds. Block deals (BL) repeat a symbol at a
#: different price, and the remaining series are debt, rights, and small-lot listings.
_NSE_SERIES = frozenset({"EQ", "BE", "BZ"})
_BSE_GROUPS = frozenset({"A", "B", "E", "F", "M", "MT", "T", "TS", "X", "XT", "Z", "ZP", "P", "G", "GS"})

_UDIFF_COLUMNS = (
    "TradDt",
    "Sgmt",
    "Src",
    "FinInstrmTp",
    "ISIN",
    "TckrSymb",
    "SctySrs",
    "FinInstrmNm",
    "OpnPric",
    "HghPric",
    "LwPric",
    "ClsPric",
    "PrvsClsgPric",
    "TtlTradgVol",
    "TtlTrfVal",
    "TtlNbOfTxsExctd",
)


def looks_like_udiff(content: bytes) -> bool:
    return content[:2048].decode("utf-8-sig", errors="ignore").startswith("TradDt,BizDt,Sgmt,Src")


def parse_udiff_cash(content: bytes) -> DailyFile:
    """Read an NSE or BSE cash-market UDiFF file."""
    reader = csv.DictReader(io.StringIO(_decode(content)))
    lacking = [c for c in _UDIFF_COLUMNS if c not in (reader.fieldnames or [])]
    if lacking:
        raise InvalidRequestError(f"Not a UDiFF cash-market file. Missing columns: {', '.join(lacking[:5])}.")
    out: DailyFile | None = None
    seen: set[str] = set()
    for row in reader:
        source = (row["Src"] or "").strip().upper()
        if source not in ("NSE", "BSE"):
            raise DataQualityError(f"Unexpected exchange '{source[:10]}' in the file.")
        day = date.fromisoformat(row["TradDt"].strip()[:10])
        if out is None:
            out = DailyFile(source, day)
        if day != out.day or source != out.exchange:
            raise DataQualityError("The file mixes trading days or exchanges.")
        series = (row["SctySrs"] or "").strip().upper()
        wanted = _NSE_SERIES if source == "NSE" else _BSE_GROUPS
        if (row["Sgmt"] or "").strip().upper() != "CM" or series not in wanted:
            out.skipped["other_segment_or_series"] = out.skipped.get("other_segment_or_series", 0) + 1
            continue
        symbol = f"{row['TckrSymb'].strip().upper()}{'.NS' if source == 'NSE' else '.BO'}"
        if symbol in seen:
            out.skipped["repeated_symbol"] = out.skipped.get("repeated_symbol", 0) + 1
            continue
        seen.add(symbol)
        out.rows.append(
            DailyRow(
                symbol=symbol,
                name=(row["FinInstrmNm"] or "").strip()[:200] or symbol,
                isin=(row["ISIN"] or "").strip().upper(),
                exchange="XNSE" if source == "NSE" else "XBOM",
                series=series,
                day=day,
                open=to_float(row["OpnPric"]),
                high=to_float(row["HghPric"]),
                low=to_float(row["LwPric"]),
                close=to_float(row["ClsPric"]),
                previous_close=to_float(row["PrvsClsgPric"]),
                volume=to_float(row["TtlTradgVol"], default=0.0),
                turnover=to_float(row["TtlTrfVal"], default=0.0),
                trades=to_float(row["TtlNbOfTxsExctd"], default=0.0),
            )
        )
    if out is None or not out.rows:
        raise InvalidRequestError("The file has no cash-market shares.")
    return out


def udiff_bars(rows: Iterable[DailyRow]) -> dict[str, RawBars]:
    result: dict[str, RawBars] = {}
    for row in rows:
        result.setdefault(row.symbol, RawBars()).add(
            _midnight(row.day), row.open, row.high, row.low, row.close, row.volume
        )
    return result
