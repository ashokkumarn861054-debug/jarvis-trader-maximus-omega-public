"""What the words of trading mean, and how to do the first things in this application. Fixed texts, no figures.

The assistant uses them for "What is a stop loss?" and "How do I start?". They need neither a price nor an AI model.
"""

from __future__ import annotations

import re

HELP = (
    "I look at prices, charts, news, and your paper account, and I say what the evidence shows. You can ask, for "
    "example:\n"
    "- How is Nifty today?\n"
    "- How is the market today?\n"
    "- Should I buy Reliance?\n"
    "- How far could Bitcoin move in a week?\n"
    "- What is the news on TCS?\n"
    "- How many shares of Infosys could I buy?\n"
    "- How is my paper account doing?\n"
    "- How risky is my portfolio?\n"
    "- Which strategy worked on Reliance?\n"
    "- Is the system healthy?\n"
    "I also explain words, for example “What is a stop loss?”. I never place, change, or cancel an order, and nobody "
    "can know where a price will go."
)
#: What to say first when somebody asks for a deed. The assistant has no way to do any of them.
CANNOT = {
    "order": "Nothing was bought or sold: I cannot place orders. You can, on the Paper trading page.",
    "no order": "Nothing was bought or sold: I cannot place orders.",
    "position": "Nothing was changed. I cannot close a position, move a stop, or cancel an order. You can: on the "
    "Paper trading page every position has the buttons Close and Move stop, and every waiting order has Cancel.",
    "alert": "I cannot set an alert. You can, on the Alerts page: choose the instrument, the condition, and the "
    "price, and a notice comes when it happens while the application runs.",
}

_MEANINGS: dict[tuple[str, ...], str] = {
    ("rsi", "relative strength index"):
        "The RSI compares recent rises with recent falls on a scale from 0 to 100. Above 70 a price has risen fast, "
        "below 30 it has fallen fast. That alone does not say that it turns.",
    ("macd",):
        "The MACD is the gap between a fast and a slow average of the price, with an average of that gap beside it. "
        "It shows whether a move gains or loses speed. It follows the price, so it is late at turns.",
    ("moving average", "sma", "ema", "simple moving average", "exponential moving average"):
        "A moving average is the average price of the last bars, for example of 20 or 200 days. It hides small moves "
        "and shows the direction. An SMA counts every bar equally, an EMA counts the newest ones more.",
    ("vwap", "volume weighted average price"):
        "The VWAP is the average price since the start of the day, weighted by how much was traded at each price. "
        "Large buyers compare their own price with it.",
    ("atr", "average true range"):
        "The ATR is the usual size of one bar's move, with the gap before it. It helps to put a stop outside the "
        "ordinary noise.",
    ("bollinger band", "bollinger"):
        "Bollinger bands are two lines, two standard deviations above and below a 20-bar average. They are wide in "
        "wild times and narrow in calm ones.",
    ("adx",):
        "The ADX says how strong a trend is, on a scale from 0 to 100, and not which way it goes. Below 20 there is "
        "hardly a trend, above 25 there is one.",
    ("support", "resistance", "support and resistance"):
        "Support is a price at which falls stopped more than once, and resistance one at which rises stopped. Both "
        "describe the past and can break at any time.",
    ("trend", "uptrend", "downtrend"):
        "A trend is a direction that a price keeps for a while: higher highs and higher lows on the way up, lower "
        "ones on the way down.",
    ("breakout",):
        "A breakout is a move out of a range in which the price stayed for some time. Many breakouts fail, and the "
        "price comes back.",
    ("candle", "candlestick", "candlestick chart"):
        "A candle shows one period, for example a day. Its body runs from the first to the last price, and the thin "
        "lines reach to the highest and the lowest.",
    ("volume",):
        "Volume is how many shares, coins, or contracts changed hands in a period.",
    ("volatility",):
        "Volatility is how much a price swings, usually given for a year. With 20%, a price ends about two of three "
        "years within 20% of where it began, if the future is like the past.",
    ("stop loss", "stop", "sl"):
        "A stop loss is a price at which a losing position is closed, so that one trade cannot cost much more than "
        "you planned. In a gap or a fast fall the real price can be worse than the stop.",
    ("take profit", "target", "profit target", "tp"):
        "A take profit is a price at which a winning position is closed by itself.",
    ("limit order",):
        "A limit order buys at your price or lower, or sells at your price or higher. It may never be filled.",
    ("market order",):
        "A market order buys or sells at once at the best price there is. It is nearly always filled, but you do not "
        "know the exact price before.",
    ("stop order",):
        "A stop order waits until the price reaches your level, and then becomes a market order.",
    ("paper trading", "paper trade", "paper order", "paper account", "demo account", "virtual trading"):
        "Paper trading is practice: real prices and made-up money. Here a paper order passes the same risk check as "
        "a real one, and the usual charges are counted.",
    ("lot", "lot size"):
        "A lot is the smallest quantity that can be traded. For a share it is usually 1. For a future the exchange "
        "sets it, and changes it from time to time: ask me for the lot size of the Nifty future.",
    ("margin",):
        "Margin is the part of a position's worth that a broker holds as security. When losses eat it up, the broker "
        "asks for more or closes the position.",
    ("leverage",):
        "Leverage means a position that is worth more than the money behind it. It multiplies the gain and the loss "
        "alike, and the loss can be larger than what was paid in.",
    ("short selling", "short", "shorting", "going short", "short position"):
        "Short selling is selling something that you do not own, to buy it back later, hopefully for less. The loss "
        "has no upper limit. In India a share can be sold short only within one day; a longer short position needs a "
        "future or an option.",
    ("future", "futures", "futures contract"):
        "A future is a contract to buy or sell at a fixed price on a fixed day. One contract is often worth many "
        "lakh rupees, and gains and losses are settled every day.",
    ("option", "options", "call option", "put option", "call", "put"):
        "An option is the right, and not the duty, to buy (a call) or to sell (a put) at a fixed price until a fixed "
        "day. The buyer can lose everything that was paid for it. The seller can lose far more than was received.",
    ("f&o", "f and o", "fno", "derivative", "derivatives", "futures and options", "options trading", "f&o trading"):
        "F&O means futures and options: contracts whose worth follows a share or an index. In studies of the "
        "regulator SEBI, about nine of ten private traders lost money with them.",
    ("etf", "exchange traded fund"):
        "An ETF is a fund that trades like a share and follows an index, a metal, or bonds. Its price can differ a "
        "little from what it follows.",
    ("index", "stock index"):
        "An index is a figure that follows the prices of many shares together. It cannot be bought itself; a fund or "
        "a future follows it.",
    ("nifty", "nifty 50", "nifty50"):
        "The Nifty 50 is an index of 50 of the largest and most traded companies on the National Stock Exchange of "
        "India.",
    ("sensex", "bse sensex"):
        "The Sensex is an index of 30 large companies on the Bombay Stock Exchange.",
    ("bank nifty", "banknifty", "nifty bank"):
        "The Nifty Bank is an index of the most traded large banks on the National Stock Exchange of India.",
    ("vix", "india vix"):
        "The India VIX is the swing that option prices expect of the Nifty over the next 30 days, given for a year. "
        "A high value means that many people pay for protection.",
    ("drawdown",):
        "The drawdown is how far an account or a price is below its highest point so far.",
    ("value at risk", "var"):
        "The value at risk is a loss that should not be exceeded on most days, for example on 19 of 20. It does not "
        "say how bad the other day can be.",
    ("sharpe ratio", "sharpe"):
        "The Sharpe ratio is the return above a safe investment, divided by the swings on the way. Above 1 is good "
        "over many years. Over a few months it is mostly luck.",
    ("win rate", "winning rate"):
        "The win rate is the share of trades that ended with a profit. It says little without the size of the wins "
        "and the losses.",
    ("profit factor",):
        "The profit factor is everything won divided by everything lost. Above 1 means a profit.",
    ("position size", "position sizing"):
        "The position size is how much to buy. A common way: as much as costs only a small, planned part of the "
        "account when the stop is hit. The button Size it by risk works that out.",
    ("spread", "bid ask spread"):
        "The spread is the gap between the price at which you can buy and the one at which you can sell. You pay it "
        "each time you buy and sell.",
    ("slippage",):
        "Slippage is the difference between the price you expected and the one you got.",
    ("liquidity",):
        "Liquidity is how much can be bought or sold without moving the price.",
    ("backtest", "back test", "backtesting", "back testing"):
        "A back-test runs a rule over past prices to see what it would have brought after charges. A good result is "
        "no proof for the future: with enough tries, something always looks good.",
    ("hedge", "hedging"):
        "A hedge is a second position that gains when the first one loses, so that less is at stake.",
    ("diversification",):
        "Diversification means holding things that do not fall together, so that one bad surprise costs less.",
    ("circuit", "circuit limit", "upper circuit", "lower circuit", "circuit breaker"):
        "A circuit is the most that a share may move on one day at an Indian exchange, for example 5%, 10%, or 20%. "
        "At the limit there may be nobody to trade with, so a stop cannot protect you there.",
    ("dividend",):
        "A dividend is a part of the profit that a company pays to its shareholders. On the day from which buyers no "
        "longer get it, a share usually opens lower by about that amount.",
    ("ipo",):
        "In an IPO a company sells its shares to the public for the first time. This application has no orders for "
        "one; the share can be looked at once it trades.",
    ("bull market", "bull", "bullish"):
        "Bullish means expecting higher prices. In a bull market prices rise for months or years.",
    ("bear market", "bear", "bearish"):
        "Bearish means expecting lower prices. In a bear market prices fall for months or longer, often by 20% and "
        "more.",
    ("intraday", "intraday trading", "day trading"):
        "Intraday trading means buying and selling on the same day. Charges and spreads are paid on every trade, and "
        "most people lose money with it.",
    ("swing trading",):
        "Swing trading means holding a position for some days or weeks, to catch one move.",
    ("share", "stock", "equity"):
        "A share is a small part of a company. Its price is what others pay for it now, and it can fall to nothing.",
    ("mutual fund",):
        "A mutual fund collects the money of many people and buys shares or bonds with it. It is bought from the fund "
        "at one price a day, and not in this application.",
    ("sip", "systematic investment plan"):
        "In a SIP the same amount is invested every month, whatever the price. It spreads the moment of buying, and it "
        "does not protect from a loss.",
    ("demat account", "demat"):
        "A demat account holds your shares in electronic form. In India you need one to buy real shares, and a broker "
        "opens it for you.",
    ("broker", "stock broker"):
        "A broker passes your orders to the exchange and keeps your account. Without one you can only practice here.",
    ("market cap", "market capitalization", "market capitalisation"):
        "The market cap is what all shares of a company cost together: the price times the number of shares.",
    ("p/e", "p/e ratio", "pe", "pe ratio", "price to earnings ratio"):
        "The P/E ratio is the price of a share divided by the yearly profit per share. A high one means that people "
        "expect growth, or that the share is expensive. This application has no company figures.",
    ("bond", "bonds", "government bond"):
        "A bond is a loan to a state or a company that pays interest. When interest rates rise, the price of an older "
        "bond falls.",
    ("inflation", "cpi"):
        "Inflation is how fast prices in shops rise. When it is higher than expected, central banks may raise interest "
        "rates, and shares and bonds often fall. The News page has the dates of the next figures.",
    ("gdp", "gross domestic product"):
        "The GDP is the worth of everything that a country makes in a period. Its growth shows how the economy does.",
    ("repo rate", "interest rate", "policy rate"):
        "The repo rate is the interest at which the Reserve Bank of India lends money to banks. A change of it moves "
        "loans, bank shares, and the rupee. Ask me for the next RBI date.",
    ("nse", "national stock exchange"):
        "The NSE is the National Stock Exchange of India in Mumbai, the largest one in the country. Its symbols end in "
        ".NS here, and its best-known index is the Nifty 50.",
    ("bse", "bombay stock exchange"):
        "The BSE is the older stock exchange of Mumbai. Its symbols end in .BO here, and its best-known index is the "
        "Sensex.",
    ("difference between nse and bse", "difference between bse and nse", "nse and bse", "bse and nse"):
        "Both are stock exchanges in Mumbai, and most large companies trade on both at nearly the same price. More is "
        "traded on the NSE, so buying and selling there usually costs a little less. Symbols end in .NS for the NSE "
        "and in .BO for the BSE.",
    ("sebi",):
        "SEBI is the Securities and Exchange Board of India. It makes the rules for exchanges, brokers, and funds.",
    ("rbi", "reserve bank of india"):
        "The RBI is the Reserve Bank of India, the central bank. It sets the repo rate and watches over the banks.",
    ("supertrend",):
        "The Supertrend is a line that follows a price at a distance of some ATR. When the price crosses it, the line "
        "changes sides. In a market without a trend it changes sides often, and each time too late.",
    ("ichimoku", "ichimoku cloud"):
        "The Ichimoku cloud draws several averages at once. A price above the cloud points up, one below it down, and "
        "inside it there is no direction.",
    ("fibonacci", "fibonacci retracement", "fibonacci level"):
        "Fibonacci levels divide the last large move at 38%, 50%, and 62%. Many people look at them, but there is no "
        "proof that prices turn there more often than elsewhere.",
    ("stochastic", "stochastic oscillator"):
        "The stochastic compares the last price with the highest and lowest of the last bars, from 0 to 100. Above 80 "
        "the price is near its high, below 20 near its low.",
}  # fmt: skip
_BY_NAME = {name: text for names, text in _MEANINGS.items() for name in names}
#: Words that are explained and have a price of their own too. The price follows the explanation.
_PRICED = frozenset({
    "nifty", "nifty 50", "nifty50", "sensex", "bse sensex", "bank nifty", "banknifty", "nifty bank", "vix", "india vix",
})  # fmt: skip
_ASKS_MEANING = re.compile(
    r"^(?:(?:what|whats|what's) (?:is|are|does|do)?|explain|define|describe|(?:the )?meaning of|tell me (?:about|what)"
    r"|how does|how do) ?(?:me )?(?:is )?(?:an? |the |meant by |meaning of )*(.+?)"
    r"(?: (?:mean|means|is|are|work|works|meaning))?"
    r"(?: in (?:the )?(?:trading|markets?|stocks?|share market|finance))?$"
)
_CHANGE = (
    "On the Paper trading page every position has the buttons Close and Move stop, and every waiting order has Cancel."
)
_ALERTS = (
    "On the Alerts page choose the instrument, the condition, and the price. A notice comes when it happens while "
    "the application runs."
)
_CONNECT = (
    "Open the Brokers page and choose your broker. Its keys are typed there, on your own computer, and never in a "
    "question. A connection first only reads. Real orders stay locked until you allow them there, step by step."
)
_MONEY = (
    "The paper account holds practice money, so nothing is paid in or out. On the Paper trading page, Start again "
    "sets another starting amount. Money at a real broker is moved only in the app of the broker."
)
_RESET = (
    "I cannot reset the account. You can: on the Paper trading page press Start again, and choose the starting amount."
)
_START = (
    "Start with paper trading: real prices and practice money. Choose an instrument on the Markets page, or ask me "
    "about one. On the Paper trading page set the side, the quantity, and a stop loss, press Check risk and cost, "
    "and then Place paper order. The button Size it by risk works out a quantity that risks little. Real money needs "
    "your own broker account and your own permission on the Brokers page, and most people lose money with short-term "
    "trading."
)
_SAFE = (
    "The paper account is practice: its money is not real, so nothing real can be lost there. I only read and explain, "
    "and I have no way to send an order. Real orders are locked. They need your own broker account, your permission on "
    "the Brokers page, and your confirmation of every order. With real money, losses are common, and with futures and "
    "borrowed money they can be larger than what was paid in."
)
_FREE = (
    "Paper trading costs nothing, and you choose its practice money yourself when you press Start again on the Paper "
    "trading page. With real money, use only what you could lose without harm. A share costs its price and the "
    "charges, and one future is often worth many lakh rupees."
)
_EARN = (
    "Nobody can say, and whoever promises it is not honest. Most people who trade often lose money after charges. Here "
    "you can find out without risk: trade on paper for some months, and look at the result on the Paper trading page."
)
_LOGIN = (
    "The Settings page changes your password and signs out every device. Everything is stored on your own computer, "
    "and there is no account with anybody else."
)
_HOW = r"\bhow (?:do|can|should|to)\b.*\b"
_HOW_TO = (
    (
        r"\bhow much (?:money |cash |capital )?(?:do|should|must) i (?:need|have|start|invest)\b"
        r"|\b(?:minimum|least) (?:amount|money|capital|balance)\b",
        _FREE,
    ),
    (
        r"\bhow much\b.*\b(?:i|you|we) (?:earn|make|win|profit)\b|\b(?:daily|monthly) income\b"
        r"|\b(?:become|get|be) (?:a )?(?:rich|millionaire|crorepati)\b"
        r"|\bguaranteed?\b.*\b(?:profits?|returns?|income)\b",
        _EARN,
    ),
    (r"\b(?:change|forgot|reset)\b.*\bpassword\b|\bdelete\b.*\baccount\b|\b(?:log|sign) ?out\b", _LOGIN),
    (
        r"\b(?:is|are) (?:this|it|the app|these|my) (?:\w+ )?(?:real|safe|fake|legal|genuine)\b"
        r"|\b(?:is|are) (?:this|it) (?:with )?real\b|\b(?:can|could|will) i lose (?:my |real |any |all )*money\b"
        r"|\b(?:is|are) (?:the )?paper (?:trading|account|orders?|money) (?:real|safe)\b",
        _SAFE,
    ),
    (_HOW + r"(?:cancel|close|exit)\b.*\b(?:orders?|positions?|trades?)\b", _CHANGE),
    (_HOW + r"(?:move|change|set)\b.*\bstop\b", _CHANGE),
    (_HOW + r"(?:alerts?|notifications?)\b", _ALERTS),
    (_HOW + r"(?:connect|link|add)\b.*\b(?:broker|upstox|zerodha|kite|alpaca|oanda|account)\b", _CONNECT),
    (r"\b(?:add|deposit|put in|withdraw|transfer|load)\b.*\b(?:money|funds?|cash|balance|profits?)\b", _MONEY),
    (r"\b(?:reset|restart)\b.*\b(?:account|paper|balance)\b|\bstart (?:again|over)\b", _RESET),
    (_HOW + r"(?:start|begin|learn|trade|invest)\b(?!.*\b(?:strateg\w+|system|server)\b)", _START),
    (_HOW + r"(?:place|make|put)\b.*\b(?:orders?|trades?)\b", _START),
    (_HOW + r"(?:buy|sell)\b.*\b(?:shares?|stocks?|coins?|crypto|futures?|options?)$", _START),
    (r"\bi(?:'m| am) (?:new|a beginner)\b|^what (?:should|can|do) i do(?: now| next| first| today| here)*$", _START),
)
_THANKS = re.compile(r"^(?:ok(?:ay)? |great |good |nice )?(?:thanks|thank you|thankyou|thx|dhanyavad)\b")
_HELLO = re.compile(r"^(?:hi|hello|hey|namaste|namaskar|good (?:morning|afternoon|evening|night))\b")


def _plain(question: str) -> str:
    text = re.sub(r"[?!.,“”\"()]+", " ", question.lower().replace("’", "'").replace("-", " "))
    return " ".join(text.split())


def _word_in(question: str) -> str | None:
    found = _ASKS_MEANING.match(_plain(question))
    word = found[1].strip() if found is not None else ""
    return next((w for w in (word, word.removesuffix("s")) if w in _BY_NAME), None)


def meaning_in(question: str) -> str | None:
    """The explanation that a question asks for, when it is about a word and about nothing else."""
    word = _word_in(question)
    return None if word is None else _BY_NAME[word]


def is_priced(question: str) -> bool:
    """Whether the word that is explained also has a price, such as Nifty."""
    return _word_in(question) in _PRICED


def how_to(question: str) -> str | None:
    """How to do the first things here, for a question that names no instrument."""
    text = _plain(question)
    return next((answer for form, answer in _HOW_TO if re.search(form, text)), None)


def small_talk(question: str) -> str | None:
    """A friendly word back, when a sentence asks nothing."""
    text = _plain(question)
    if _THANKS.match(text):
        return "You are welcome. Ask me when you want to know something else."
    if _HELLO.match(text) and len(text.split()) <= 4:
        return "Hello. What would you like to know? For example: How is Nifty today? Or: How is my paper account doing?"
    return None
