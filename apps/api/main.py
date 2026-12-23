"""FastAPI application for JARVIS TRADER — MAXIMUS OMEGA 4.2.0."""

from __future__ import annotations

import hashlib
import importlib.metadata
import secrets
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from adapters.forex.registry import list_all_instruments
from core.configuration.settings import Settings
from core.contracts.schemas import BacktestRequest, DemoOrderRequest
from core.events.bus import EventBus
from core.exceptions import (
    ImageValidationError,
    InsufficientDataError,
    JarvisError,
    LiveTradingDisabledError,
    ProviderUnavailableError,
    RateLimitExceededError,
    RiskRejectionError,
    SecurityError,
    StaleMarketDataError,
)
from core.security.crypto import (
    create_signed_token,
    hash_password,
    verify_password,
    verify_signed_token,
)
from core.security.guards import SlidingWindowRateLimiter
from infrastructure.database.models import (
    AnalysisRecord,
    ApiKeyRecord,
    AuditLogRecord,
    DemoAccountRecord,
    DemoOrderRecord,
    MonitorRuleRecord,
    NotificationRecord,
    ScreenshotRecord,
    UserPreferenceRecord,
    UserRecord,
)
from infrastructure.database.session import DatabaseManager
from services.agents.orchestrator import AutonomousTradingAgent
from services.agents.specialists import TenSpecialistOrchestrator
from services.ai_gateway.gateway import AIGateway
from services.execution.demo_engine import DemoExecutionEngine
from services.execution.live_boundary import LiveExecutionBoundary
from services.intelligence.engine import TradingIntelligenceEngine
from services.intelligence.layered_engine import EightLayerIntelligenceEngine
from services.market_data.service import MarketDataService
from services.monitoring.monitor import MonitoringService
from services.news.intelligence import NewsAndEventService
from services.ocr.extractor import ChartOCRExtractor
from services.quantitative.advanced_indicators import compute_advanced_quant
from services.quantitative.ml_regime import fit_and_predict_ml_regime
from services.research.advanced_research import (
    optimize_forex_portfolio,
    run_monte_carlo_and_bootstrap,
)
from services.research.backtester import run_backtest
from services.research.fundamentals import CurrencyMacroSnapshot, evaluate_fx_fundamentals
from services.research.robustness import evaluate_strategy_robustness
from services.research.strategy_registry import StrategyRegistry
from services.research.stress_scenarios import run_portfolio_stress_scenarios
from services.risk.authority import IndependentRiskAuthority
from services.vision.annotator import render_annotated_chart
from services.vision.pipeline import VisionPipeline


class AuthCredentials(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=8, max_length=128)


class MarketAnalysisRequest(BaseModel):
    instrument: str = "EURUSD"
    timeframe: str = "H1"
    regime: str = "trend_up"


class MonitorCreateRequest(BaseModel):
    instrument: str
    condition_type: str
    target_price: float = Field(gt=0.0)


class EmergencyStopRequest(BaseModel):
    active: bool


class MonteCarloAPIRequest(BaseModel):
    trade_returns_pct: list[float] = Field(min_length=5, max_length=2000)
    initial_capital: float = Field(default=10000.0, ge=100.0)
    simulations: int = Field(default=1000, ge=100, le=5000)
    seed: int = 42


class PortfolioOptRequest(BaseModel):
    instruments: list[str] = Field(default_factory=lambda: ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD"])
    timeframe: str = "H1"


class AgentRunRequest(BaseModel):
    instrument: str = "EURUSD"
    timeframe: str = "H1"
    requested_action: str = "PROPOSE_DEMO_ORDER"


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    scopes: str = "read,analyze,demo"


class PreferencesUpdateRequest(BaseModel):
    default_instrument: str = "EURUSD"
    default_timeframe: str = "H1"
    default_risk_pct: float = Field(default=0.01, gt=0.0, le=0.02)
    watchlist: list[str] = Field(default_factory=lambda: ["EURUSD", "GBPUSD", "USDJPY"])


class AccountResetRequest(BaseModel):
    starting_balance: float = Field(ge=100.0, le=10_000_000.0)


class PartialCloseRequest(BaseModel):
    close_lots: float = Field(gt=0.0, le=100.0)


class JournalNoteRequest(BaseModel):
    note: str = Field(min_length=1, max_length=1000)


class FundamentalRequest(BaseModel):
    instrument: str = "EURUSD"
    base_macro: CurrencyMacroSnapshot
    quote_macro: CurrencyMacroSnapshot


class StressTestRequest(BaseModel):
    instrument: str = "EURUSD"
    timeframe: str = "H1"
    position_lots: float = Field(default=0.25, gt=0.0, le=50.0)
    account_equity: float = Field(default=10000.0, ge=100.0)


class NewsIngestRequest(BaseModel):
    items: list[dict[str, Any]]


class AppContainer:
    """Dependency injection container for all v4.2.0 domain services."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.event_bus = EventBus()
        self.db = DatabaseManager(settings.database_url)
        self.db.create_tables()
        self.rate_limiter = SlidingWindowRateLimiter(max_requests=settings.rate_limit_per_minute)
        self.vision = VisionPipeline(
            storage_dir=settings.storage_dir,
            encryption_key=settings.encryption_key,
            max_bytes=settings.max_upload_bytes,
        )
        self.ocr = ChartOCRExtractor()
        self.market_data = MarketDataService(
            stale_threshold_seconds=settings.market_data_stale_seconds,
            twelve_data_api_key=settings.twelve_data_api_key,
            alpha_vantage_api_key=settings.alpha_vantage_api_key,
        )
        self.ai_gateway = AIGateway(settings=settings)
        self.intelligence = TradingIntelligenceEngine(
            vision=self.vision,
            ocr=self.ocr,
            market_data=self.market_data,
            ai_gateway=self.ai_gateway,
        )
        self.risk_authority = IndependentRiskAuthority()
        self.layered_intelligence = EightLayerIntelligenceEngine(
            market_data=self.market_data,
            base_engine=self.intelligence,
            risk_authority=self.risk_authority,
            event_bus=self.event_bus,
        )
        self.news_service = NewsAndEventService(news_api_key=settings.news_api_key)
        self.agent = AutonomousTradingAgent(
            layered_engine=self.layered_intelligence,
            event_bus=self.event_bus,
        )
        self.ten_specialists = TenSpecialistOrchestrator(
            market_data=self.market_data,
            layered_engine=self.layered_intelligence,
            news_service=self.news_service,
            event_bus=self.event_bus,
        )
        self.demo_execution = DemoExecutionEngine(
            db_manager=self.db,
            market_data=self.market_data,
            risk_authority=self.risk_authority,
        )
        self.live_boundary = LiveExecutionBoundary(settings=settings)
        self.monitoring = MonitoringService(db_manager=self.db, market_data=self.market_data)
        self.strategy_registry = StrategyRegistry()
        self.request_count = 0
        self.total_latency_ms = 0.0


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings.from_env()
    container = AppContainer(cfg)

    app = FastAPI(
        title=cfg.app_name,
        version=cfg.version,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
    )
    app.state.container = container

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(cfg.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key"],
    )

    @app.middleware("http")
    async def security_tracing_and_rate_limit_middleware(request: Request, call_next: Any) -> Any:
        trace_id = request.headers.get("X-Trace-ID") or uuid.uuid4().hex[:16]
        t0 = time.perf_counter()
        client_key = request.client.host if request.client else "unknown"
        try:
            container.rate_limiter.check(client_key)
        except RateLimitExceededError as exc:
            return JSONResponse(status_code=429, content={"error": exc.code, "detail": exc.message})

        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        container.request_count += 1
        container.total_latency_ms += elapsed_ms

        response.headers["X-Trace-ID"] = trace_id
        response.headers["X-Response-Time-Ms"] = f"{elapsed_ms:.2f}"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'"
        )
        return response

    @app.exception_handler(JarvisError)
    async def jarvis_error_handler(_request: Request, exc: JarvisError) -> JSONResponse:
        status_map: dict[type[JarvisError], int] = {
            LiveTradingDisabledError: 403,
            SecurityError: 401,
            ImageValidationError: 400,
            InsufficientDataError: 422,
            StaleMarketDataError: 409,
            RiskRejectionError: 422,
            ProviderUnavailableError: 503,
        }
        code = 400
        for cls, http_code in status_map.items():
            if isinstance(exc, cls):
                code = http_code
                break
        body: dict[str, Any] = {"error": exc.code, "detail": exc.message}
        if isinstance(exc, RiskRejectionError):
            body["reasons"] = exc.reasons
        return JSONResponse(status_code=code, content=body)

    def get_current_user(
        authorization: str | None = Header(default=None),
        x_api_key: str | None = Header(default=None),
    ) -> UserRecord:
        if x_api_key:
            key_hash = hashlib.sha256(x_api_key.encode("utf-8")).hexdigest()
            with container.db.session() as db:
                rec = db.execute(
                    select(ApiKeyRecord).where(ApiKeyRecord.key_hash == key_hash, ApiKeyRecord.is_revoked.is_(False))
                ).scalar_one_or_none()
                if rec is None:
                    raise HTTPException(status_code=401, detail="Invalid or revoked API key.")
                user = db.execute(
                    select(UserRecord).where(UserRecord.id == rec.user_id, UserRecord.is_active.is_(True))
                ).scalar_one_or_none()
                if user is None:
                    raise HTTPException(status_code=401, detail="API key owner not active.")
                return user

        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing Bearer token or X-API-Key.")
        token = authorization.split(" ", 1)[1].strip()
        payload = verify_signed_token(token, cfg.secret_key)
        user_id = str(payload.get("sub", ""))
        with container.db.session() as db:
            user = db.execute(
                select(UserRecord).where(UserRecord.id == user_id, UserRecord.is_active.is_(True))
            ).scalar_one_or_none()
            if user is None:
                raise HTTPException(status_code=401, detail="User account not found or inactive.")
            return user

    @app.get("/", response_class=HTMLResponse)
    def serve_workstation() -> HTMLResponse:
        html_path = Path(__file__).resolve().parent.parent / "web" / "index.html"
        if not html_path.exists():
            return HTMLResponse("<h1>JARVIS TRADER — MAXIMUS OMEGA 4.2.0 API Online</h1>")
        return HTMLResponse(html_path.read_text(encoding="utf-8"))

    # --- Health, Readiness, Metrics, SBOM & Providers ---
    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        with container.db.session() as db:
            chain_ok, audit_count = container.db.verify_audit_chain(db)
        return {
            "status": "ok" if chain_ok else "degraded",
            "app": cfg.app_name,
            "version": cfg.version,
            "env": cfg.env,
            "live_trading_enabled": False,
            "audit_chain_valid": chain_ok,
            "audit_events": audit_count,
            "event_bus_handler_errors": container.event_bus.handler_errors,
            "market_data": container.market_data.provider_health(),
        }

    @app.get("/api/v1/ready")
    def readiness() -> dict[str, Any]:
        with container.db.session() as db:
            chain_ok, _ = container.db.verify_audit_chain(db)
        return {"ready": chain_ok, "version": cfg.version, "database": "ok"}

    @app.get("/api/v1/metrics", response_class=PlainTextResponse)
    def prometheus_metrics() -> str:
        avg_ms = container.total_latency_ms / max(container.request_count, 1)
        return (
            f"jarvis_http_requests_total {container.request_count}\n"
            f"jarvis_http_latency_avg_ms {avg_ms:.3f}\n"
            f"jarvis_semantic_cache_hits_total {container.layered_intelligence.cache.hits}\n"
            f"jarvis_semantic_cache_misses_total {container.layered_intelligence.cache.misses}\n"
            f"jarvis_event_bus_handler_errors_total {container.event_bus.handler_errors}\n"
            f"jarvis_live_trading_enabled 0\n"
        )

    @app.get("/api/v1/security/sbom")
    def generate_sbom(_user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        components = [
            {"type": "library", "name": d.metadata["Name"], "version": d.version}
            for d in sorted(importlib.metadata.distributions(), key=lambda d: d.metadata["Name"].lower())
        ]
        return {
            "bomFormat": "CycloneDX-Lite",
            "specVersion": "1.5",
            "componentCount": len(components),
            "components": components[:100],
        }

    @app.get("/api/v1/providers/diagnostics")
    def provider_diagnostics(_user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        entries: list[dict[str, Any]] = [
            {
                "name": "deterministic_forex_fixture",
                "category": "market_data",
                "state": "DEMO_MODE",
                "detail": "Synthetic reproducible Forex fixture active (not live broker feed).",
            },
            {
                "name": "twelve_data",
                "category": "market_data",
                "state": "DEGRADED"
                if container.market_data.twelve_data.breaker.is_open()
                else ("CONNECTED" if container.market_data.twelve_data.is_configured() else "DISCONNECTED"),
                "detail": "Requires JARVIS_TWELVE_DATA_API_KEY.",
            },
            {
                "name": "alpha_vantage",
                "category": "market_data",
                "state": "DEGRADED"
                if container.market_data.alpha_vantage.breaker.is_open()
                else ("CONNECTED" if container.market_data.alpha_vantage.is_configured() else "DISCONNECTED"),
                "detail": "Requires JARVIS_ALPHA_VANTAGE_API_KEY.",
            },
            {
                "name": "paper_broker_simulator",
                "category": "execution",
                "state": "DEMO_MODE",
                "detail": "Real-money live trading permanently disabled (live_trading_enabled=False).",
            },
        ]
        for ai in container.ai_gateway.provider_status():
            state = "DEGRADED" if ai["circuit_open"] else ("CONNECTED" if ai["configured"] else "DISCONNECTED")
            if ai["provider"] == "deterministic_local":
                state = "DEMO_MODE"
            entries.append(
                {
                    "name": ai["provider"],
                    "category": "ai_reasoning",
                    "state": state,
                    "detail": f"model={ai['model']}",
                }
            )
        return {"live_trading_enabled": False, "providers": entries}

    @app.get("/api/v1/providers")
    def providers(_user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        return {
            "ai_providers": container.ai_gateway.provider_status(),
            "market_data": container.market_data.provider_health(),
            "broker": container.live_boundary.broker_connection_procedure(),
            "live_trading_enabled": False,
        }

    @app.get("/api/v1/live/readiness")
    def live_readiness(user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            chain_ok, _ = container.db.verify_audit_chain(db)
            acct = container.demo_execution.get_or_create_account(db, user.id)
            check = container.live_boundary.evaluate_readiness(
                audit_chain_valid=chain_ok,
                emergency_stop_active=acct.emergency_stop,
            )
            return {
                "ready": check.ready,
                "live_trading_enabled": check.live_trading_enabled,
                "checks": check.checks,
                "blocking_reasons": check.blocking_reasons,
                "connection_procedure": container.live_boundary.broker_connection_procedure(),
            }

    @app.get("/api/v1/audit/verify")
    def verify_audit(_user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            valid, count = container.db.verify_audit_chain(db)
        return {"audit_chain_valid": valid, "total_events": count}

    @app.get("/api/v1/audit/logs")
    def list_audit_logs(_user: UserRecord = Depends(get_current_user)) -> list[dict[str, Any]]:
        with container.db.session() as db:
            rows = db.execute(select(AuditLogRecord).order_by(AuditLogRecord.id.desc()).limit(50)).scalars().all()
            return [
                {
                    "id": r.id,
                    "event_type": r.event_type,
                    "actor_id": r.actor_id,
                    "entry_hash": r.entry_hash[:16],
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ]

    # --- Auth & API Keys ---
    @app.post("/api/v1/auth/register")
    def register(creds: AuthCredentials) -> dict[str, Any]:
        email = creds.email.strip().lower()
        if "@" not in email:
            raise HTTPException(status_code=400, detail="Valid email address required.")
        with container.db.session() as db:
            existing = db.execute(select(UserRecord).where(UserRecord.email == email)).scalar_one_or_none()
            if existing is not None:
                raise HTTPException(status_code=409, detail="Email is already registered.")
            user = UserRecord(
                id=f"usr_{uuid.uuid4().hex[:14]}",
                email=email,
                password_hash=hash_password(creds.password),
                role="trader",
            )
            db.add(user)
            db.flush()
            container.demo_execution.get_or_create_account(db, user.id)
            container.db.append_audit_event(db, "USER_REGISTERED", user.id, {"email": email})
            token = create_signed_token(
                {"sub": user.id, "email": user.email, "role": user.role},
                cfg.secret_key,
                cfg.session_ttl_minutes,
            )
            return {"user_id": user.id, "email": user.email, "access_token": token, "token_type": "bearer"}

    @app.post("/api/v1/auth/login")
    def login(creds: AuthCredentials) -> dict[str, Any]:
        email = creds.email.strip().lower()
        with container.db.session() as db:
            user = db.execute(
                select(UserRecord).where(UserRecord.email == email, UserRecord.is_active.is_(True))
            ).scalar_one_or_none()
            if user is None or not verify_password(creds.password, user.password_hash):
                raise HTTPException(status_code=401, detail="Invalid email or password.")
            container.db.append_audit_event(db, "USER_LOGIN", user.id, {"email": email})
            token = create_signed_token(
                {"sub": user.id, "email": user.email, "role": user.role},
                cfg.secret_key,
                cfg.session_ttl_minutes,
            )
            return {"user_id": user.id, "email": user.email, "access_token": token, "token_type": "bearer"}

    @app.get("/api/v1/auth/me")
    def me(user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        return {"user_id": user.id, "email": user.email, "role": user.role, "live_trading_enabled": False}

    @app.post("/api/v1/keys")
    def create_api_key(req: ApiKeyCreateRequest, user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        raw_key = f"jrv_{secrets.token_urlsafe(24)}"
        rec = ApiKeyRecord(
            id=f"key_{uuid.uuid4().hex[:12]}",
            user_id=user.id,
            name=req.name,
            key_prefix=raw_key[:10],
            key_hash=hashlib.sha256(raw_key.encode("utf-8")).hexdigest(),
            scopes=req.scopes,
        )
        with container.db.session() as db:
            db.add(rec)
            container.db.append_audit_event(db, "API_KEY_CREATED", user.id, {"key_id": rec.id, "name": req.name})
        return {"key_id": rec.id, "api_key": raw_key, "prefix": rec.key_prefix, "scopes": rec.scopes}

    @app.delete("/api/v1/keys/{key_id}")
    def revoke_api_key(key_id: str, user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            rec = db.execute(
                select(ApiKeyRecord).where(ApiKeyRecord.id == key_id, ApiKeyRecord.user_id == user.id)
            ).scalar_one_or_none()
            if rec is None:
                raise HTTPException(status_code=404, detail="API key not found.")
            rec.is_revoked = True
            container.db.append_audit_event(db, "API_KEY_REVOKED", user.id, {"key_id": key_id})
        return {"status": "revoked", "key_id": key_id}

    @app.get("/api/v1/preferences")
    def get_preferences(user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            pref = db.execute(
                select(UserPreferenceRecord).where(UserPreferenceRecord.user_id == user.id)
            ).scalar_one_or_none()
            if pref is None:
                return {
                    "default_instrument": "EURUSD",
                    "default_timeframe": "H1",
                    "default_risk_pct": 0.01,
                    "watchlist": ["EURUSD", "GBPUSD", "USDJPY"],
                }
            return {
                "default_instrument": pref.default_instrument,
                "default_timeframe": pref.default_timeframe,
                "default_risk_pct": pref.default_risk_pct,
                "watchlist": pref.watchlist_json,
            }

    @app.put("/api/v1/preferences")
    def update_preferences(
        req: PreferencesUpdateRequest, user: UserRecord = Depends(get_current_user)
    ) -> dict[str, Any]:
        with container.db.session() as db:
            pref = db.execute(
                select(UserPreferenceRecord).where(UserPreferenceRecord.user_id == user.id)
            ).scalar_one_or_none()
            if pref is None:
                pref = UserPreferenceRecord(user_id=user.id)
                db.add(pref)
            pref.default_instrument = req.default_instrument.upper()
            pref.default_timeframe = req.default_timeframe.upper()
            pref.default_risk_pct = req.default_risk_pct
            pref.watchlist_json = [s.upper() for s in req.watchlist]
        return {"status": "updated"}

    @app.get("/api/v1/history/export")
    def export_history(user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            analyses = db.execute(select(AnalysisRecord).where(AnalysisRecord.user_id == user.id)).scalars().all()
            orders = db.execute(select(DemoOrderRecord).where(DemoOrderRecord.user_id == user.id)).scalars().all()
            return {
                "user_id": user.id,
                "analyses_count": len(analyses),
                "orders_count": len(orders),
                "analyses": [a.report_json for a in analyses],
                "orders": [
                    {
                        "order_id": o.id,
                        "instrument": o.instrument,
                        "side": o.side,
                        "lots": o.quantity_lots,
                        "status": o.status,
                        "realized_pnl": o.realized_pnl,
                    }
                    for o in orders
                ],
            }

    @app.delete("/api/v1/auth/account")
    def delete_account(user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            db.execute(delete(ApiKeyRecord).where(ApiKeyRecord.user_id == user.id))
            db.execute(delete(UserPreferenceRecord).where(UserPreferenceRecord.user_id == user.id))
            db.execute(delete(NotificationRecord).where(NotificationRecord.user_id == user.id))
            db.execute(delete(MonitorRuleRecord).where(MonitorRuleRecord.user_id == user.id))
            db.execute(delete(DemoOrderRecord).where(DemoOrderRecord.user_id == user.id))
            db.execute(delete(DemoAccountRecord).where(DemoAccountRecord.user_id == user.id))
            db.execute(delete(AnalysisRecord).where(AnalysisRecord.user_id == user.id))
            db.execute(delete(ScreenshotRecord).where(ScreenshotRecord.user_id == user.id))
            db.execute(delete(UserRecord).where(UserRecord.id == user.id))
            container.db.append_audit_event(db, "USER_ACCOUNT_DELETED", user.id, {})
        return {"status": "deleted", "user_id": user.id}

    # --- Screenshot Intelligence, 8-Layer, Quant, News & 10-Specialist Agent ---
    @app.post("/api/v1/screenshots/analyze")
    async def analyze_screenshot(
        file: UploadFile = File(...),
        instrument_override: str | None = None,
        timeframe_override: str | None = None,
        user: UserRecord = Depends(get_current_user),
    ) -> dict[str, Any]:
        raw = await file.read()
        scr_intel, storage_name = container.intelligence.inspect_screenshot(raw)
        report = container.intelligence.generate_trade_report(
            instrument=instrument_override,
            timeframe=timeframe_override,
            screenshot=scr_intel,
        )
        with container.db.session() as db:
            db.add(
                ScreenshotRecord(
                    id=scr_intel.screenshot_id,
                    user_id=user.id,
                    storage_filename=storage_name,
                    mime_type=scr_intel.quality.mime_type,
                    sha256=scr_intel.quality.sha256,
                    size_bytes=scr_intel.quality.file_size_bytes,
                    encrypted=True,
                )
            )
            db.add(
                AnalysisRecord(
                    id=report.analysis_id,
                    user_id=user.id,
                    screenshot_id=scr_intel.screenshot_id,
                    instrument=report.instrument,
                    timeframe=report.timeframe,
                    direction=report.direction.value,
                    report_json=report.model_dump(mode="json"),
                )
            )
            container.db.append_audit_event(
                db,
                "SCREENSHOT_ANALYZED",
                user.id,
                {
                    "screenshot_id": scr_intel.screenshot_id,
                    "analysis_id": report.analysis_id,
                    "direction": report.direction.value,
                    "prompt_injection_detected": scr_intel.ocr.prompt_injection_detected,
                },
            )
        return report.model_dump(mode="json")

    @app.post("/api/v1/analysis/market")
    def analyze_market(
        req: MarketAnalysisRequest,
        user: UserRecord = Depends(get_current_user),
    ) -> dict[str, Any]:
        candles = container.market_data.get_ohlcv(req.instrument, req.timeframe, count=120, regime=req.regime)
        report = container.intelligence.generate_trade_report(
            instrument=req.instrument,
            timeframe=req.timeframe,
            candles=candles,
        )
        with container.db.session() as db:
            db.add(
                AnalysisRecord(
                    id=report.analysis_id,
                    user_id=user.id,
                    screenshot_id=None,
                    instrument=report.instrument,
                    timeframe=report.timeframe,
                    direction=report.direction.value,
                    report_json=report.model_dump(mode="json"),
                )
            )
        return report.model_dump(mode="json")

    @app.post("/api/v1/screenshots/annotate")
    async def annotate_screenshot(
        file: UploadFile = File(...),
        _user: UserRecord = Depends(get_current_user),
    ) -> Response:
        raw = await file.read()
        bgr, _quality = container.vision.validate_and_decode(raw)
        enhanced = container.vision.normalize_and_enhance(bgr)
        elements = container.vision.extract_visual_elements(enhanced)
        png_bytes = render_annotated_chart(enhanced, elements)
        return Response(content=png_bytes, media_type="image/png")

    @app.post("/api/v1/quant/ml-regime")
    def quant_ml_regime(req: MarketAnalysisRequest, _user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        candles = container.market_data.get_ohlcv(req.instrument, req.timeframe, count=160, regime=req.regime)
        return fit_and_predict_ml_regime(candles).model_dump(mode="json")

    @app.post("/api/v1/quant/advanced")
    def quant_advanced(req: MarketAnalysisRequest, _user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        candles = container.market_data.get_ohlcv(req.instrument, req.timeframe, count=160, regime=req.regime)
        htf = container.market_data.get_ohlcv(req.instrument, "H4" if req.timeframe != "H4" else "D1", count=80)
        return compute_advanced_quant(candles, higher_tf_candles=htf).model_dump(mode="json")

    @app.post("/api/v1/intelligence/layered")
    def layered_intelligence(
        req: MarketAnalysisRequest,
        _user: UserRecord = Depends(get_current_user),
    ) -> dict[str, Any]:
        res = container.layered_intelligence.analyze(
            instrument=req.instrument,
            timeframe=req.timeframe,
            regime_hint=req.regime,
        )
        return res.model_dump(mode="json")

    @app.post("/api/v1/agent/run")
    def run_agent(req: AgentRunRequest, user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        res = container.agent.run_workflow(
            instrument=req.instrument,
            timeframe=req.timeframe,
            requested_action=req.requested_action,
        )
        with container.db.session() as db:
            container.db.append_audit_event(
                db,
                "AGENT_WORKFLOW_RUN",
                user.id,
                {"run_id": res.run_id, "final_state": res.final_state.value, "decision": res.decision},
            )
        return res.model_dump(mode="json")

    @app.post("/api/v1/agent/specialists")
    def run_ten_specialists(req: MarketAnalysisRequest, user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        res = container.ten_specialists.run_all_specialists(req.instrument, req.timeframe)
        with container.db.session() as db:
            container.db.append_audit_event(
                db,
                "TEN_SPECIALIST_RUN",
                user.id,
                {"orchestration_id": res.orchestration_id, "decision": res.consolidated_decision},
            )
        return res.model_dump(mode="json")

    @app.post("/api/v1/news/ingest")
    def ingest_news(req: NewsIngestRequest, _user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        added, dups = container.news_service.ingest_items(req.items, provenance="confirmed_release")
        return {"added": added, "duplicates_filtered": dups}

    @app.get("/api/v1/news/{instrument}")
    def get_news(instrument: str, _user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        return container.news_service.summarize_for_instrument(instrument).model_dump(mode="json")

    @app.get("/api/v1/analyses")
    def list_analyses(user: UserRecord = Depends(get_current_user)) -> list[dict[str, Any]]:
        with container.db.session() as db:
            rows = (
                db.execute(
                    select(AnalysisRecord)
                    .where(AnalysisRecord.user_id == user.id)
                    .order_by(AnalysisRecord.created_at.desc())
                    .limit(25)
                )
                .scalars()
                .all()
            )
            return [r.report_json for r in rows]

    # --- Market Data & WebSocket Stream ---
    @app.get("/api/v1/markets/instruments")
    def instruments() -> list[dict[str, Any]]:
        return [
            {
                "symbol": s.symbol,
                "market": s.market.value,
                "pip_size": s.pip_size,
                "typical_spread_pips": s.typical_spread_pips,
                "validated": s.validated,
                "sessions": list(s.sessions),
            }
            for s in list_all_instruments()
        ]

    @app.get("/api/v1/markets/quote/{instrument}")
    def get_quote(instrument: str) -> dict[str, Any]:
        return container.market_data.get_quote(instrument).model_dump(mode="json")

    @app.get("/api/v1/markets/ohlcv/{instrument}")
    def get_ohlcv(
        instrument: str, timeframe: str = "H1", count: int = 120, regime: str = "trend_up"
    ) -> list[dict[str, Any]]:
        candles = container.market_data.get_ohlcv(instrument, timeframe=timeframe, count=count, regime=regime)
        return [c.model_dump(mode="json") for c in candles]

    @app.websocket("/api/v1/ws/stream/{instrument}")
    async def ws_quote_stream(websocket: WebSocket, instrument: str) -> None:
        await websocket.accept()
        try:
            q = container.market_data.get_quote(instrument)
            await websocket.send_json({"type": "quote", "data": q.model_dump(mode="json")})
        except Exception as exc:
            await websocket.send_json({"type": "error", "detail": str(exc)})
        finally:
            await websocket.close()

    # --- Demo Trading & Risk Authority ---
    @app.post("/api/v1/demo/account/reset")
    def reset_demo_account(req: AccountResetRequest, user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            acct = container.demo_execution.reset_account_balance(db, user.id, req.starting_balance)
            return {"account_id": acct.id, "balance": acct.balance, "equity": acct.equity}

    @app.post("/api/v1/demo/orders/{order_id}/partial-close")
    def partial_close_demo_order(
        order_id: str, req: PartialCloseRequest, user: UserRecord = Depends(get_current_user)
    ) -> dict[str, Any]:
        with container.db.session() as db:
            return container.demo_execution.partial_close_position(db, user.id, order_id, req.close_lots)

    @app.post("/api/v1/demo/orders/{order_id}/journal")
    def add_order_journal(
        order_id: str, req: JournalNoteRequest, user: UserRecord = Depends(get_current_user)
    ) -> dict[str, Any]:
        with container.db.session() as db:
            return container.demo_execution.add_journal_note(db, user.id, order_id, req.note)

    @app.post("/api/v1/demo/orders/evaluate-triggers")
    def evaluate_order_triggers(user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            return container.demo_execution.evaluate_sl_tp_triggers(db, user.id)

    @app.get("/api/v1/demo/analytics")
    def demo_analytics(user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            return container.demo_execution.performance_analytics(db, user.id)

    @app.get("/api/v1/demo/portfolio")
    def demo_portfolio(user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            return container.demo_execution.portfolio_summary(db, user.id)

    @app.post("/api/v1/demo/orders")
    def submit_demo_order(req: DemoOrderRequest, user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            order, decision = container.demo_execution.submit_order(db, user.id, req)
            return {
                "order_id": order.id,
                "instrument": order.instrument,
                "side": order.side,
                "quantity_lots": order.quantity_lots,
                "fill_price": order.fill_price,
                "spread_cost": order.spread_cost,
                "slippage_cost": order.slippage_cost,
                "commission_cost": order.commission_cost,
                "status": order.status,
                "risk_decision": decision.model_dump(mode="json"),
            }

    @app.post("/api/v1/demo/orders/{order_id}/close")
    def close_demo_order(order_id: str, user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            order = container.demo_execution.close_position(db, user.id, order_id)
            return {"order_id": order.id, "status": order.status, "realized_pnl": order.realized_pnl}

    @app.get("/api/v1/demo/orders")
    def list_demo_orders(user: UserRecord = Depends(get_current_user)) -> list[dict[str, Any]]:
        with container.db.session() as db:
            rows = (
                db.execute(
                    select(DemoOrderRecord)
                    .where(DemoOrderRecord.user_id == user.id)
                    .order_by(DemoOrderRecord.created_at.desc())
                    .limit(50)
                )
                .scalars()
                .all()
            )
            return [
                {
                    "order_id": o.id,
                    "instrument": o.instrument,
                    "side": o.side,
                    "quantity_lots": o.quantity_lots,
                    "fill_price": o.fill_price,
                    "stop_loss": o.stop_loss,
                    "take_profit": o.take_profit,
                    "status": o.status,
                    "realized_pnl": o.realized_pnl,
                    "rejection_reason": o.rejection_reason,
                    "created_at": o.created_at.isoformat() if o.created_at else None,
                }
                for o in rows
            ]

    @app.post("/api/v1/demo/emergency-stop")
    def set_emergency_stop(req: EmergencyStopRequest, user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            acct = container.demo_execution.set_emergency_stop(db, user.id, req.active)
            return {"account_id": acct.id, "emergency_stop": acct.emergency_stop}

    # --- Monitoring & Notifications ---
    @app.post("/api/v1/monitors")
    def create_monitor(req: MonitorCreateRequest, user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            rule = container.monitoring.create_rule(db, user.id, req.instrument, req.condition_type, req.target_price)
            return {
                "rule_id": rule.id,
                "instrument": rule.instrument,
                "condition_type": rule.condition_type,
                "target_price": rule.target_price,
                "is_active": rule.is_active,
            }

    @app.get("/api/v1/monitors")
    def list_monitors(user: UserRecord = Depends(get_current_user)) -> list[dict[str, Any]]:
        with container.db.session() as db:
            rows = (
                db.execute(
                    select(MonitorRuleRecord)
                    .where(MonitorRuleRecord.user_id == user.id)
                    .order_by(MonitorRuleRecord.created_at.desc())
                )
                .scalars()
                .all()
            )
            return [
                {
                    "rule_id": r.id,
                    "instrument": r.instrument,
                    "condition_type": r.condition_type,
                    "target_price": r.target_price,
                    "is_active": r.is_active,
                    "triggered": r.triggered,
                }
                for r in rows
            ]

    @app.post("/api/v1/monitors/evaluate")
    def evaluate_monitors(_user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        with container.db.session() as db:
            notifs = container.monitoring.evaluate_all_active(db)
            return {"evaluated": True, "notifications_generated": len(notifs)}

    @app.get("/api/v1/notifications")
    def list_notifications(user: UserRecord = Depends(get_current_user)) -> list[dict[str, Any]]:
        with container.db.session() as db:
            rows = (
                db.execute(
                    select(NotificationRecord)
                    .where(NotificationRecord.user_id == user.id)
                    .order_by(NotificationRecord.created_at.desc())
                    .limit(30)
                )
                .scalars()
                .all()
            )
            return [
                {
                    "id": n.id,
                    "severity": n.severity,
                    "title": n.title,
                    "message": n.message,
                    "created_at": n.created_at.isoformat() if n.created_at else None,
                }
                for n in rows
            ]

    # --- Research: Backtest, Robustness, Monte Carlo & Portfolio Optimization ---
    @app.get("/api/v1/strategies")
    def list_strategies(_user: UserRecord = Depends(get_current_user)) -> list[dict[str, Any]]:
        return container.strategy_registry.list_strategies()

    @app.post("/api/v1/strategies/compare")
    def compare_strategies(req: MarketAnalysisRequest, _user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        candles = container.market_data.get_ohlcv(req.instrument, req.timeframe, count=240, regime=req.regime)
        return container.strategy_registry.compare_all(req.instrument, req.timeframe, candles).model_dump(mode="json")

    @app.post("/api/v1/research/stress-test")
    def stress_test_scenarios(req: StressTestRequest, _user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        candles = container.market_data.get_ohlcv(req.instrument, req.timeframe, count=120)
        return run_portfolio_stress_scenarios(
            req.instrument, candles, position_lots=req.position_lots, account_equity=req.account_equity
        ).model_dump(mode="json")

    @app.post("/api/v1/research/fundamentals")
    def fundamentals(req: FundamentalRequest, _user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        return evaluate_fx_fundamentals(req.instrument, req.base_macro, req.quote_macro).model_dump(mode="json")

    @app.post("/api/v1/research/backtest")
    def backtest(req: BacktestRequest, _user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        candles = container.market_data.get_ohlcv(req.instrument, req.timeframe, count=360)
        return run_backtest(req, candles).model_dump(mode="json")

    @app.post("/api/v1/research/robustness")
    def robustness(req: BacktestRequest, _user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        candles = container.market_data.get_ohlcv(req.instrument, req.timeframe, count=300)
        return evaluate_strategy_robustness(req, candles).model_dump(mode="json")

    @app.post("/api/v1/research/monte-carlo")
    def monte_carlo(req: MonteCarloAPIRequest, _user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        return run_monte_carlo_and_bootstrap(
            req.trade_returns_pct,
            initial_capital=req.initial_capital,
            simulations=req.simulations,
            seed=req.seed,
        ).model_dump(mode="json")

    @app.post("/api/v1/research/portfolio-optimize")
    def portfolio_optimize(req: PortfolioOptRequest, _user: UserRecord = Depends(get_current_user)) -> dict[str, Any]:
        series = {
            sym.upper(): container.market_data.get_ohlcv(sym.upper(), req.timeframe, count=160)
            for sym in req.instruments
        }
        return optimize_forex_portfolio(series).model_dump(mode="json")

    return app


app = create_app()
