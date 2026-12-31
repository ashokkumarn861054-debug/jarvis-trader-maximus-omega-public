"""The instruments that a person means by everyday names."""

import pytest

from services.markets.names import contract_not_here, instrument_in, instruments_in, quantity_in, unknown_symbol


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


@pytest.mark.parametrize(
    ("text", "symbol"),
    [
        ("NIFTY future", "NIFTYFUT"), ("How are Nifty futures?", "NIFTYFUT"), ("bank nifty fut", "BANKNIFTYFUT"),
        ("a Nifty option", "NIFTYOPT"), ("SPY options", "SPYOPT"), ("gold future", "GC"),
    ],
)  # fmt: skip
def test_a_contract_is_not_what_it_follows(text: str, symbol: str) -> None:
    assert instruments_in(text) == [symbol]
    assert contract_not_here(text) is None


def test_a_contract_that_is_not_here_is_said_to_be_missing() -> None:
    """Without the exchange's list there is no future on a share. The share is looked at, and the answer says so."""
    assert (instruments_in("Reliance futures"), contract_not_here("Reliance futures")) == (["RELIANCE.NS"], "future")
    assert (instruments_in("bank nifty options"), contract_not_here("bank nifty options")) == (["BANKNIFTY"], "option")
    assert contract_not_here("What are my options with Reliance?") is None


def test_a_complete_symbol_that_nobody_knows_is_never_shortened_to_another() -> None:
    """Before, NIFTY-25JAN26.FUT was read as "Nifty", and the answer was about the index."""
    for symbol in ("NIFTY-25JAN26.FUT", "NIFTY-IT.IX", "GOLD-05FEB26.MCX", "SENSEX-29JAN26.BFUT"):
        text = f"How many {symbol} should I buy?"
        assert (instruments_in(text), unknown_symbol(text)) == ([], symbol)
    assert unknown_symbol("How is WIPRO.NS?") is None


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
