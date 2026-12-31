"""Builds every service once and wires them together."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import httpx

from core.configuration.settings import Settings
from core.exceptions import ConfigurationError, RateLimitExceededError
from core.observability import METRICS, get_logger
from core.security.guards import SlidingWindowRateLimiter
from infrastructure.backup import DailyBackup
from infrastructure.database.migrate import current_revision, head_revision, upgrade_database
from infrastructure.database.session import AuditVerification, DatabaseManager
from services.accounts.service import AccountService
from services.agents.platform import AgentPlatform
from services.agents.runner import AgentRunner
from services.agents.supervisor import Supervisor
from services.ai_gateway.contracts import AIProvider
from services.ai_gateway.gateway import AIGateway
from services.companion.pairing import Pairings
from services.council.council import Council
from services.execution.gateway.assembly import assemble
from services.execution.gateway.switches import KillSwitches
from services.execution.paper import PaperTradingEngine
from services.jobs.catalog import build_jobs
from services.jobs.leases import JobLeases, process_name
from services.jobs.worker import BackgroundWorker, Job
from services.market_data.files import PriceFiles
from services.market_data.service import MarketDataService
from services.market_data.streaming import PriceStream
from services.markets.listings import ListingBook
from services.monitoring.attention import Attention, Parts
from services.monitoring.machine import usable_cores
from services.monitoring.monitor import MonitoringService
from services.monitoring.notifications import NotificationCenter
from services.news.calendar import coverage
from services.news.company import CompanyNews
from services.news.desk import NewsDesk
from services.news.service import NewsService
from services.research.forecasts import ForecastBook
from services.research.lab import StrategyLab
from services.research.trials import StrategyTrials
from services.risk.authority import IndependentRiskAuthority
from services.risk.dashboard import RiskDashboard
from services.risk.policy import RiskPolicy
from services.vision.pipeline import VisionPipeline
from services.vision.screenshots import ScreenshotService

log = get_logger(__name__)

#: How often the worker looks at broker accounts with an open order. Quiet ones are looked at every few minutes.
BROKER_SYNC_SECONDS = 15.0


class AppContainer:
    """Every service of one running application. Tests build it with their own market data."""

    def __init__(
        self,
        settings: Settings,
        *,
        market_data: MarketDataService | Callable[[DatabaseManager], MarketDataService] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        broker_client: httpx.Client | None = None,
        news_client: httpx.Client | None = None,
        ai_providers: Mapping[str, AIProvider] | None = None,
    ) -> None:
        self.settings = settings
        self.clock = clock
        self.started_at = clock()
        self.db = DatabaseManager(settings.database_url, audit_secret=settings.secret_key)
        self.rate_limiter = SlidingWindowRateLimiter(settings.rate_limit_per_minute)
        self.listings = ListingBook(self.db, allowed=settings.upstox_private_use, clock=clock)
        if market_data is None:
            self.market_data = MarketDataService.from_settings(settings, self.db)
        else:
            self.market_data = market_data if isinstance(market_data, MarketDataService) else market_data(self.db)
        policy = RiskPolicy.from_json(settings.risk_policy_json) if settings.risk_policy_json.strip() else RiskPolicy()
        self.risk_authority = IndependentRiskAuthority(policy, jurisdiction=settings.jurisdiction)
        self.switches = KillSwitches(self.db, clock)
        self.paper = PaperTradingEngine(
            self.db,
            self.market_data,
            self.risk_authority,
            currency=settings.paper_account_currency,
            starting_balance=settings.paper_starting_balance,
            clock=clock,
            stopped=self.switches.covers,
        )
        self.trials = StrategyTrials(self.db, self.market_data, clock)
        self.brokers = assemble(
            self.db, settings, clock, self.market_data, self.risk_authority, self.switches, self.paper.user_limits,
            self.trials.ready, client=broker_client,
        )  # fmt: skip
        self.accounts = AccountService(self.db, settings, clock=clock)
        self.pairings = Pairings(self.accounts, clock)
        self.risk_dashboard = RiskDashboard(self.market_data, self.paper)
        self.monitoring = MonitoringService(self.db, self.market_data, clock=clock)
        self.notifications = NotificationCenter(self.db)
        self.news_desk = NewsDesk(self.db, clock, allowed=settings.news_sources, client=news_client)
        self.company_news = CompanyNews(self.db, clock, self.brokers.accounts, self.market_data)
        self.news = NewsService(self.db, clock, self.news_desk, self.company_news)
        self.backup = DailyBackup(settings, clock)
        pipeline = VisionPipeline(
            settings.storage_dir, settings.encryption_key, settings.max_upload_bytes, settings.max_image_pixels
        )
        self.screenshots = ScreenshotService(self.db, settings.storage_dir, pipeline, clock, self.market_data)
        self.lab = StrategyLab(self.db, self.market_data, clock=clock, trials=self.trials)
        self.price_files = PriceFiles(self.db, self.market_data, clock)
        self.price_stream = PriceStream(self.market_data)
        self.leases = JobLeases(self.db, process_name(), clock)
        self.forecasts = ForecastBook(self.db, self.market_data, clock)
        self.worker = BackgroundWorker(
            self.leases,
            build_jobs(
                db=self.db,
                paper=self.paper,
                monitoring=self.monitoring,
                check_audit=self.check_audit,
                storage_dir=settings.storage_dir,
                retention_days=settings.data_retention_days,
                interval_seconds=settings.worker_interval_seconds,
                extra=(
                    Job("broker_accounts", BROKER_SYNC_SECONDS, 120.0, self.sync_brokers),
                    Job("forecast_scores", 3_600.0, 900.0, self._score_forecasts),
                    Job("paper_trials", 3_600.0, 1_800.0, self.trials.follow_all),
                    Job("instrument_list", 3_600.0, 600.0, self.listings.refresh_if_due),
                    Job("news_sources", 300.0, 600.0, self.news_desk.refresh_if_due),
                    # A little longer than the 15 minutes after which Upstox is asked about a share again.
                    Job("company_news", 960.0, 600.0, self._follow_company_news),
                    Job("daily_backup", 86_400.0, 1_800.0, self.backup.run),
                    Job("attention", 120.0, 120.0, lambda: self.attention.tell()),
                ),
            ),
        )
        self._audit_lock = threading.Lock()
        self._audit: AuditVerification | None = None
        self._audit_checked = 0.0
        self._heavy = threading.BoundedSemaphore(max(2, usable_cores() - 1))
        self.ai = AIGateway(settings, self.db, providers=ai_providers, clock=clock)
        self.agent_platform = AgentPlatform(
            settings=settings, db=self.db, market_data=self.market_data, paper=self.paper, lab=self.lab,
            monitoring=self.monitoring, notifications=self.notifications, accounts=self.accounts, leases=self.leases,
            brokers=self.brokers.overview, forecasts=self.forecasts, health=self.health,
            last_audit=lambda: self.last_audit, ai_status=self.ai.status, clock=clock, news=self.news,
        )  # fmt: skip
        self.agent_runner = AgentRunner()
        self.supervisor = Supervisor(self.agent_runner, self.ai)
        self.council = Council(
            self.agent_platform, self.agent_runner, self.supervisor, self.ai,
            session_budget_usd=settings.council_max_cost_usd, clock=clock,
        )  # fmt: skip

        self.attention = Attention(
            self.db, settings, clock, self.leases, self.backup,
            Parts(
                worker=lambda: str(self._worker_state()),
                audit_valid=lambda: self._audit.valid if self._audit is not None else None,
                rhythm={j.name: j.every_seconds for j in self.worker.jobs},
                sources=self.market_data.provider_status,
                ai=self.ai.status,
                agent_queues=self.agent_runner.load,
                news=self.news_desk.states,
                calendar=coverage,
            ),
        )  # fmt: skip

    def _score_forecasts(self) -> str:
        found = self.forecasts.score_due()
        return f"{found['scored']} forecasts scored, {found['waiting']} waiting"

    def _follow_company_news(self) -> str:
        return self.company_news.follow_watchlists(lambda user_id: self.accounts.preferences(user_id)["watchlist"])

    def sync_brokers(self) -> str:
        """Compare every connected broker account that is due with the broker, and apply the emergency stops."""
        looked = changed = differing = failed = 0
        for account in self.brokers.accounts.connected():
            if not self.brokers.sync.is_due(account):
                continue
            report = self.brokers.sync.sync(account)
            looked += 1
            changed += report.orders_changed
            differing += bool(report.differences)
            failed += not report.ok
            self.brokers.gateway.enforce_stops(account)
        return f"{looked} accounts compared, {changed} orders changed, {differing} with differences, {failed} failed"

    # Life cycle -----------------------------------------------------------------------------------------

    def prepare_database(self) -> None:
        """Upgrade the schema, or refuse to start on an old one when upgrades are run separately."""
        if self.settings.auto_create_schema:
            self._copy_before_upgrade()
            result = upgrade_database(self.settings.database_url)
            log.info("database_ready", extra={"action": result.action, "revision": result.to_revision})
            return
        current, head = current_revision(self.settings.database_url), head_revision()
        if current != head:
            raise ConfigurationError(
                f"The database schema is {current or 'missing'} and this version needs {head}. "
                "Run: python -m scripts.migrate"
            )

    def _copy_before_upgrade(self) -> None:
        """A newer version may change the tables. The way back is a copy from just before."""
        if not self.backup.has_data:
            return
        before, after = current_revision(self.settings.database_url), head_revision()
        if before != after:
            made = self.backup.before(after)
            log.info("database_copied_before_upgrade", extra={"file": made.name})

    def start(self) -> None:
        self.settings.storage_dir.mkdir(parents=True, exist_ok=True)
        self.prepare_database()
        self.listings.load()
        self.check_audit()
        if self.settings.worker_enabled:
            self.worker.start()

    def stop(self) -> None:
        self.worker.stop()
        self.council.close()
        self.agent_runner.close()
        self.brokers.accounts.close()
        self.ai.close()
        self.market_data.close()
        self.listings.close()
        self.db.dispose()

    # Audit chain ----------------------------------------------------------------------------------------

    def check_audit(self, max_age_seconds: float = 0.0) -> AuditVerification:
        """Verify the whole audit chain, or return the last result if it is recent enough.

        Reading the chain gets slower as it grows, so public health checks only ever use the last result.
        """
        with self._audit_lock:
            if self._audit is not None and time.monotonic() - self._audit_checked < max_age_seconds:
                return self._audit
            with METRICS.timer("audit_verification_ms"), self.db.read_session() as db:
                outcome = self.db.verify_audit(db)
            self._audit, self._audit_checked = outcome, time.monotonic()
        METRICS.gauge("audit_chain_valid", 1.0 if outcome.valid else 0.0)
        if not outcome.valid:
            log.error("audit_chain_broken", extra={"entry": outcome.first_bad_id, "detail": outcome.detail})
        return outcome

    @property
    def last_audit(self) -> AuditVerification | None:
        return self._audit

    # Heavy work -----------------------------------------------------------------------------------------

    @contextmanager
    def heavy_work(self, wait_seconds: float = 20.0) -> Iterator[None]:
        """Limit how many long calculations run at once, so that prices and orders stay quick."""
        if not self._heavy.acquire(timeout=wait_seconds):
            METRICS.increment("heavy_work_refused_total")
            raise RateLimitExceededError("The server is busy with other calculations. Try again shortly.", 15)
        try:
            yield
        finally:
            self._heavy.release()

    def _worker_state(self) -> str:
        tick = self.worker.seconds_since_tick()
        if not self.settings.worker_enabled:
            return "separate"
        return "running" if self.worker.running and tick is not None and tick < 600 else "stopped"

    def health(self) -> dict[str, Any]:
        """Cheap facts only: nothing here gets slower as the database grows."""
        try:
            database = "ok" if self.db.ping() else "unavailable"
        except Exception as exc:
            log.warning("database_unavailable", extra={"error": type(exc).__name__})
            database = "unavailable"
        audit, worker = self._audit, self._worker_state()
        healthy = database == "ok" and (audit is None or audit.valid) and worker != "stopped"
        return {
            "status": "ok" if healthy else "degraded",
            "app": self.settings.app_name,
            "version": self.settings.version,
            "env": self.settings.env,
            "live_trading_enabled": self.settings.live_trading_enabled,
            "database": database,
            "audit_chain_valid": audit.valid if audit is not None else None,
            "audit_checked_at": audit.verified_at.isoformat() if audit is not None else None,
            "worker": worker,
        }
