"""Puts the parts of broker trading together, so that the application and the tests use exactly the same ones."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

import httpx
from sqlalchemy.orm import Session

from core.configuration.settings import Settings
from infrastructure.database.session import DatabaseManager
from services.brokers.accounts import BrokerAccounts
from services.brokers.permits import PermitOffice
from services.execution.gateway.authorizations import LiveAuthorizations
from services.execution.gateway.book import OrderBook
from services.execution.gateway.facts import FactDesk
from services.execution.gateway.judge import Judge
from services.execution.gateway.locks import AccountLocks
from services.execution.gateway.overview import BrokerOverview
from services.execution.gateway.service import OrderGateway
from services.execution.gateway.standing import Standing
from services.execution.gateway.switches import KillSwitches
from services.execution.gateway.sync import AccountSync
from services.market_data.service import MarketDataService
from services.risk.authority import IndependentRiskAuthority
from services.risk.policy import RiskPolicy


@dataclass(frozen=True)
class BrokerTrading:
    accounts: BrokerAccounts
    authorizations: LiveAuthorizations
    switches: KillSwitches
    gateway: OrderGateway
    sync: AccountSync
    overview: BrokerOverview


def assemble(
    db: DatabaseManager,
    settings: Settings,
    clock: Callable[[], datetime],
    market_data: MarketDataService,
    authority: IndependentRiskAuthority,
    switches: KillSwitches,
    limits: Callable[[str], RiskPolicy],
    strategy_ready: Callable[[Session, str, str, str], tuple[bool, str]],
    *,
    client: httpx.Client | None = None,
    process_id: str | None = None,
) -> BrokerTrading:
    """``process_id`` names this run of the program. A permission for real money ends with the run it was given to."""
    office, locks = PermitOffice(clock), AccountLocks()
    accounts = BrokerAccounts(db, settings, clock, office, client=client)
    authorizations = LiveAuthorizations(db, settings, clock, switches, process_id or uuid.uuid4().hex)
    book, desk = OrderBook(db, clock), FactDesk(market_data, clock)
    standing = Standing(clock, Decimal(repr(settings.paper_starting_balance)))
    judge = Judge(
        settings, clock, market_data, authority, authorizations, switches, desk, standing, strategy_ready
    )  # fmt: skip
    sync = AccountSync(db, accounts, book, desk, standing, locks, clock)
    gateway = OrderGateway(
        db, clock, accounts, office, authority, switches, book, desk, judge, sync, locks, limits
    )  # fmt: skip
    overview = BrokerOverview(db, settings, clock, authorizations, switches)
    return BrokerTrading(accounts, authorizations, switches, gateway, sync, overview)
