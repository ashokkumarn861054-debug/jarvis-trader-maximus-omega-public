"""Environment-aware configuration with immutable safety locks."""

from __future__ import annotations

import base64
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from core.exceptions import ConfigurationError

EnvironmentName = Literal["development", "staging", "production", "test"]


@dataclass(frozen=True)
class Settings:
    """Validated application settings.

    `live_trading_enabled` is hard-locked to False and cannot be enabled via
    environment variables or runtime overrides.
    """

    env: EnvironmentName = "development"
    app_name: str = "JARVIS TRADER — MAXIMUS OMEGA 2.0"
    version: str = "2.0.0"
    host: str = "127.0.0.1"
    port: int = 8000
    database_url: str = "sqlite:///./data/jarvis.db"
    secret_key: str = field(default_factory=lambda: secrets.token_hex(32))
    encryption_key: bytes = field(default_factory=lambda: os.urandom(32))
    cors_origins: tuple[str, ...] = ("http://localhost:3000", "http://localhost:8000")
    session_ttl_minutes: int = 480
    rate_limit_per_minute: int = 120
    storage_dir: Path = Path("./data/uploads")
    max_upload_bytes: int = 10 * 1024 * 1024  # 10 MB

    # AI Gateway
    ai_primary_provider: str = "deterministic_local"
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    gemini_api_key: str | None = None
    ollama_base_url: str = "http://127.0.0.1:11434"
    ai_daily_budget_usd: float = 5.0

    # Market Data
    market_data_provider: str = "validated_local_forex"
    market_data_stale_seconds: int = 300
    alpha_vantage_api_key: str | None = None
    twelve_data_api_key: str | None = None

    # Immutable safety lock
    live_trading_enabled: Literal[False] = False

    def __post_init__(self) -> None:
        if self.live_trading_enabled is not False:
            raise ConfigurationError("live_trading_enabled must remain False.")
        if len(self.encryption_key) != 32:
            raise ConfigurationError("AES-256-GCM encryption_key must be exactly 32 bytes.")
        if self.env in ("staging", "production"):
            if len(self.secret_key) < 32 or "replace-with" in self.secret_key:
                raise ConfigurationError("Strong JARVIS_SECRET_KEY (>=32 chars) is required in staging/production.")
        if self.max_upload_bytes <= 0 or self.max_upload_bytes > 25 * 1024 * 1024:
            raise ConfigurationError("max_upload_bytes must be between 1 byte and 25 MB.")

    @classmethod
    def from_env(cls) -> Settings:
        raw_env = os.getenv("JARVIS_ENV", "development").strip().lower()
        if raw_env not in ("development", "staging", "production", "test"):
            raise ConfigurationError(f"Unsupported JARVIS_ENV: {raw_env}")
        env: EnvironmentName = raw_env  # type: ignore[assignment]

        # Reject any attempt to enable live trading via environment variable
        if os.getenv("JARVIS_LIVE_TRADING_ENABLED", "false").strip().lower() == "true":
            raise ConfigurationError("JARVIS_LIVE_TRADING_ENABLED=true is forbidden; live trading is locked off.")

        secret_key = os.getenv("JARVIS_SECRET_KEY") or secrets.token_hex(32)
        enc_b64 = os.getenv("JARVIS_ENCRYPTION_KEY_B64", "").strip()
        if enc_b64:
            try:
                encryption_key = base64.b64decode(enc_b64)
            except Exception as exc:
                raise ConfigurationError("Invalid base64 in JARVIS_ENCRYPTION_KEY_B64.") from exc
        else:
            encryption_key = os.urandom(32)

        raw_origins = os.getenv("JARVIS_CORS_ORIGINS", "http://localhost:3000,http://localhost:8000")
        cors_origins = tuple(o.strip() for o in raw_origins.split(",") if o.strip())

        return cls(
            env=env,
            app_name=os.getenv("JARVIS_APP_NAME", "JARVIS TRADER — MAXIMUS OMEGA 2.0"),
            host=os.getenv("JARVIS_HOST", "127.0.0.1"),
            port=int(os.getenv("JARVIS_PORT", "8000")),
            database_url=os.getenv("JARVIS_DATABASE_URL", "sqlite:///./data/jarvis.db"),
            secret_key=secret_key,
            encryption_key=encryption_key,
            cors_origins=cors_origins,
            session_ttl_minutes=int(os.getenv("JARVIS_SESSION_TTL_MINUTES", "480")),
            rate_limit_per_minute=int(os.getenv("JARVIS_RATE_LIMIT_PER_MINUTE", "120")),
            storage_dir=Path(os.getenv("JARVIS_STORAGE_DIR", "./data/uploads")),
            max_upload_bytes=int(os.getenv("JARVIS_MAX_UPLOAD_BYTES", str(10 * 1024 * 1024))),
            ai_primary_provider=os.getenv("JARVIS_AI_PRIMARY_PROVIDER", "deterministic_local"),
            openai_api_key=os.getenv("JARVIS_OPENAI_API_KEY") or None,
            anthropic_api_key=os.getenv("JARVIS_ANTHROPIC_API_KEY") or None,
            gemini_api_key=os.getenv("JARVIS_GEMINI_API_KEY") or None,
            ollama_base_url=os.getenv("JARVIS_OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
            ai_daily_budget_usd=float(os.getenv("JARVIS_AI_DAILY_BUDGET_USD", "5.0")),
            market_data_provider=os.getenv("JARVIS_MARKET_DATA_PROVIDER", "validated_local_forex"),
            market_data_stale_seconds=int(os.getenv("JARVIS_MARKET_DATA_STALE_SECONDS", "300")),
            alpha_vantage_api_key=os.getenv("JARVIS_ALPHA_VANTAGE_API_KEY") or None,
            twelve_data_api_key=os.getenv("JARVIS_TWELVE_DATA_API_KEY") or None,
            live_trading_enabled=False,
        )
