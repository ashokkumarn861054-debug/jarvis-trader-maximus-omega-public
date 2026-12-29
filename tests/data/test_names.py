"""The instruments that a person means by everyday names."""

import pytest

from services.markets.names import instrument_in, instruments_in, quantity_in


@pytest.mark.parametrize(
    ("text", "symbol"),
    [
        ("Should I buy Bitcoin?", "BTCUSD"), ("is ethereum going up", "ETHUSD"), ("BTC/USDT", "BTCUSDT"),
        ("Bitcoin / TetherUS, 1D, BINANCE", "BTCUSDT"), ("What about Nifty?", "NIFTY50"),
        ("bank nifty outlook", "BANKNIFTY"), ("nasdaq", "NDX"), ("S&P 500", "US500"), ("SBI", "SBIN.NS"),
        ("l&t share", "LT.NS"), ("Is M&M a good buy", "M&M.NS"), ("Dr. Reddy's", "DRREDDY.NS"),
        ("Kotak Mahindra Bank", "KOTAKBANK.NS"), ("Tech Mahindra", "TECHM.NS"), ("Google", "GOOGL"),
        ("reliance.bo", "RELIANCE.BO"), ("Should I buy wipro.ns now?", "WIPRO.NS"), ("price of silver", "XAGUSD"),
        ("Should I buy gold in rupees?", "XAUUSD"), ("gold futures", "GC"), ("SPDR Gold Shares", "GLD"),
        ("crude oil", "CL"), ("How is the euro doing?", "EURUSD"), ("euro against the rupee", "EURINR"),
        ("pound vs yen", "GBPJPY"), ("EUR_USD", "EURUSD"), ("the rupee is falling", "USDINR"),
        ("convert dollars to rupees", "USDINR"), ("What is 100 dollars in rupees", "USDINR"),
    ],
)  # fmt: skip
def test_everyday_names_find_their_instrument(text: str, symbol: str) -> None:
    assert instrument_in(text) == symbol


@pytest.mark.parametrize(
    "text",
    [
        "Should I buy it?", "Should I buy Indian Oil?", "Nifty IT outlook", "Nifty Midcap 100", "SBI Life",
        "Reliance Power", "L&T Finance", "Mahindra Finance", "Nasdaq Composite", "goldman sachs", "es",
        "Is there an event today?", "I have 7203 rupees", "Is my portfolio too risky in rupees?",
        "Should I buy Tata Motors?",
    ],
)  # fmt: skip
def test_a_name_of_something_else_finds_nothing(text: str) -> None:
    assert instruments_in(text) == []


def test_an_amount_of_money_is_not_the_instrument() -> None:
    assert instruments_in("I have 50,000 rupees or 600 dollars. Should I buy HDFC Bank?") == ["HDFCBANK.NS"]
    assert instruments_in("5 lakh rupees in bitcoin") == ["BTCUSD"]
    assert instruments_in("How does the dollar affect Infosys?") == ["INFY.NS"]


def test_several_instruments_come_in_the_order_of_the_text() -> None:
    assert instruments_in("Is ICICI Bank better than HDFC Bank, or gold?") == ["ICICIBANK.NS", "HDFCBANK.NS", "XAUUSD"]
    assert instruments_in("Which news event moved Bitcoin and the Nasdaq?") == ["BTCUSD", "NDX"]


@pytest.mark.parametrize(
    ("text", "quantity"),
    [
        ("How should I buy 2 bitcoin?", 2.0), ("buy 1,500 shares of Reliance", 1500.0),
        ("Sell INFY, 20 shares", 20.0), ("place an order for 0.5 BTC", 0.5), ("How should I buy Nifty 50?", None),
        ("I have 50,000 rupees. How should I buy HDFC Bank?", None), ("How should I buy 0 shares of TCS?", None),
    ],
)  # fmt: skip
def test_the_number_of_shares_or_coins_in_a_question(text: str, quantity: float | None) -> None:
    assert quantity_in(text) == quantity
