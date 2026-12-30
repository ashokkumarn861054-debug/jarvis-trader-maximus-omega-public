"""The APEX-QUANTUM web application.

``uvicorn apps.api.main:app`` starts it. The application object is built when it is first asked for, so
importing this module never opens a database.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from apps.api.container import AppContainer
from apps.api.errors import install_error_handlers
from apps.api.middleware import OwnNamesMiddleware, RequestContextMiddleware, parse_networks
from apps.api.routers import (
    accounts,
    alerts,
    assistant,
    brokers,
    companion,
    council,
    intelligence,
    markets,
    orders,
    paper,
    research,
    risk,
    system,
)
from core.configuration.envfile import environment
from core.configuration.settings import Settings
from core.observability import configure_logging, get_logger

log = get_logger(__name__)

WEB_ROOT = Path(__file__).resolve().parents[1] / "web"
ROUTERS = (
    system, accounts, markets, paper, risk, brokers, orders, alerts, research, assistant, council, companion,
    intelligence,
)  # fmt: skip


class _WebFiles(StaticFiles):
    """Page files. The browser asks each time whether they changed, so an upgrade shows at once."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response


def create_app(settings: Settings | None = None, *, container: AppContainer | None = None) -> FastAPI:
    """Build the application. Tests pass their own settings or services."""
    cfg = settings or (container.settings if container is not None else Settings.from_env(environment()))
    configure_logging(cfg.log_level, as_json=cfg.log_json, secrets=cfg.secret_values())
    services = container or AppContainer(cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await run_in_threadpool(services.start)
        log.info("application_started", extra={"version": cfg.version, "environment": cfg.env})
        try:
            yield
        finally:
            await services.price_stream.close()
            await run_in_threadpool(services.stop)
            log.info("application_stopped")

    app = FastAPI(
        title=cfg.app_name,
        version=cfg.version,
        description="Market research and paper trading. Broker orders are off until their owner allows them.",
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.container = services
    install_error_handlers(app)
    for module in ROUTERS:
        app.include_router(module.router)

    if cfg.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(cfg.cors_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-API-Key"],
            expose_headers=["X-Trace-ID"],
        )
    if cfg.allowed_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(cfg.allowed_hosts))
    elif cfg.env == "development":
        app.add_middleware(OwnNamesMiddleware, port=cfg.port)
    # Added last, so it runs first: refused requests get security headers and are counted too.
    app.add_middleware(
        RequestContextMiddleware,
        limiter=services.rate_limiter,
        trusted_proxies=parse_networks(cfg.trusted_proxies),
        upload_limit=cfg.max_upload_bytes,
    )

    @app.get("/", include_in_schema=False)
    def workstation() -> Response:
        page = WEB_ROOT / "index.html"
        if not page.exists():
            return HTMLResponse("<h1>APEX-QUANTUM is running. The page files are missing.</h1>")
        return FileResponse(page, headers={"Cache-Control": "no-cache"})

    @app.get("/api/docs", include_in_schema=False)
    def documentation() -> Response:
        return FileResponse(WEB_ROOT / "docs.html", headers={"Cache-Control": "no-cache"})

    @app.get(brokers.CALLBACK_PATH, include_in_schema=False)
    def broker_return() -> Response:
        """Where a broker sends the person back to. The page's script hands the answer over with their own session,
        because the sign-in cookie is not sent when another site opens this address."""
        return FileResponse(
            WEB_ROOT / "callback.html", headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        )

    @app.get("/sw.js", include_in_schema=False)
    def service_worker() -> Response:
        # It must be served from the root, because a worker only controls pages below its own address.
        return FileResponse(WEB_ROOT / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon(request: Request) -> Response:
        return FileResponse(WEB_ROOT / "assets" / "icon-192.png")

    app.mount("/web", _WebFiles(directory=WEB_ROOT, check_dir=False), name="web")
    return app


def __getattr__(name: str) -> Any:
    """Build ``app`` on first use, so that importing this module has no side effects."""
    if name == "app":
        application = create_app()
        globals()["app"] = application
        return application
    raise AttributeError(name)
