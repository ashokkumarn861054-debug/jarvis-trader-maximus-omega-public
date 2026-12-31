"""Paper trading: accounts, orders, positions, and reports.

How an order moves
------------------
1. Prices, exchange rates, and reference data are fetched first, outside any database transaction.
2. One transaction locks the account, re-reads its positions, asks the risk authority, and records the result.
   A rejected order is stored and audited like any other.
3. A market order fills at once only when the venue is open and the price is live. Otherwise it waits for the
   next open. Limit and stop orders wait for their price.

Money is kept in the account's own currency. Every change to the balance has a ledger entry, and the balance
must always equal the sum of its ledger. If it does not, no new position can be opened.
"""

from services.execution.paper.engine import OrderResult, PaperTradingEngine
from services.execution.paper.ledger import SUPPORTED_ACCOUNT_CURRENCIES
from services.execution.paper.reports import PaperReports, trade_statistics

__all__ = [
    "SUPPORTED_ACCOUNT_CURRENCIES",
    "OrderResult",
    "PaperReports",
    "PaperTradingEngine",
    "trade_statistics",
]
