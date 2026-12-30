"""Environment-aware configuration.

Design rules:

* Nothing here turns on real-money trading. ``live_trading_enabled`` only lets the owner of a broker account authorize
  it in the application, for a few hours and within bounds. It is off unless the settings file says otherwise.
* Staging and production refuse to start without real secrets. A missing key is an error, not a random
  value, because a random key silently logs everyone out and makes stored screenshots unreadable after a
  restart.
* Development and test generate secrets once and keep them in ``<data_dir>/keys`` (git-ignored) so that a
  restart does not lose sessions or encrypted files.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Literal

from core.configuration.envfile import current_names
from core.exceptions import ConfigurationError

EnvironmentName = Literal["development", "staging", "production", "test"]

APP_NAME = "APEX-QUANTUM TRADING SYSTEM"
APP_VERSION = "5.0.0"

_STRICT_ENVIRONMENTS: frozenset[str] = frozenset({"staging", "production"})
_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "replace",
    "changeme",
    "change-me",
    "change_me",
    "example",
    "placeholder",
    "your-secret",
    "your_secret",
    "insecure",
    "default",
    "secret-key",
)
_SECRET_FIELDS: frozenset[str] = frozenset(
    {
        "secret_key",
        "encryption_key",
        "openai_api_key",
        "anthropic_api_key",
        "gemini_api_key",
        "perplexity_api_key",
        "alpha_vantage_api_key",
        "twelve_data_api_key",
    }
)

#: Providers are tried in this order unless ``APEX_MARKET_DATA_PROVIDERS`` overrides it.
DEFAULT_MARKET_DATA_PROVIDERS: tuple[str, ...] = (
    "stored",
    "upstox",
    "binance",
    "kraken",
    "coinbase",
    "twelve_data",
    "alpha_vantage",
    "ecb",
)


def normalize_database_url(raw: str) -> str:
    """Accept the URL forms managed hosts hand out and select the installed PostgreSQL driver.

    Render, Heroku, and others supply ``postgres://``, which SQLAlchemy rejects, and a bare
    ``postgresql://`` selects a driver this project does not install.
    """
    url = raw.strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def sqlite_url(file: Path) -> str:
    """The address of a database file. The signs %, #, and ? are common in names but mean something in an address."""
    name = file.as_posix().replace("%", "%25").replace("#", "%23").replace("?", "%3F")
    return f"sqlite:///{name}"


def database_file(data_dir: Path) -> Path:
    """The database in the data folder. One made before version 5 keeps its name."""
    present, earlier = data_dir / "apex.db", data_dir / "jarvis.db"
    return earlier if earlier.is_file() and not present.is_file() else present


def _looks_like_placeholder(value: str) -> bool:
    lowered = value.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        return True
    return len(set(value)) < 8


def _parse_bool(name: str, raw: str) -> bool:
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off", ""):
        return False
    raise ConfigurationError(f"{name} must be true or false, not '{raw}'.")


def _split_csv(raw: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _decode_encryption_key(raw: str) -> bytes:
    try:
        key = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ConfigurationError("Invalid base64 in APEX_ENCRYPTION_KEY_B64.") from exc
    if len(key) != 32:
        raise ConfigurationError("APEX_ENCRYPTION_KEY_B64 must decode to exactly 32 bytes.")
    return key


def _load_or_create_local_secret(path: Path, nbytes: int = 32) -> bytes:
    """Read a development secret, creating it with owner-only permissions on first use."""
    if path.exists():
        existing = path.read_bytes()
        if len(existing) == nbytes:
            return existing
        raise ConfigurationError(f"Local key file {path} is damaged; delete it to generate a new one.")
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_bytes(nbytes)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # Another process won the race; use its key.
        return path.read_bytes()
    with os.fdopen(fd, "wb") as handle:
        handle.write(value)
    return value


@dataclass(frozen=True)
class Settings:
    """Validated application settings with fail-closed live-trading protection."""

    env: EnvironmentName = "development"
    app_name: str = APP_NAME
    version: str = APP_VERSION
    host: str = "127.0.0.1"
    port: int = 8000

    # Storage
    database_url: str = "sqlite:///./data/apex.db"
    data_dir: Path = Path("./data")
    storage_dir: Path = Path("./data/uploads")
    auto_create_schema: bool = True

    # Secrets
    secret_key: str = field(default_factory=lambda: secrets.token_hex(32))
    encryption_key: bytes = field(default_factory=lambda: os.urandom(32))

    # HTTP surface
    cors_origins: tuple[str, ...] = ("http://localhost:3000", "http://localhost:8000")
    allowed_hosts: tuple[str, ...] = ()
    trusted_proxies: tuple[str, ...] = ()
    session_ttl_minutes: int = 480
    rate_limit_per_minute: int = 120
    login_max_failures: int = 5
    login_lockout_seconds: int = 900
    registration_open: bool = True
    max_upload_bytes: int = 10 * 1024 * 1024
    max_image_pixels: int = 40_000_000
    data_retention_days: int = 90
    #: How many of the backups that the server makes by itself each day are kept. 0 makes none.
    backups_kept: int = 7

    # AI gateway (local-first; cloud providers are optional and off without a key)
    ai_primary_provider: str = "deterministic_local"
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    gemini_api_key: str | None = None
    perplexity_api_key: str | None = None
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.2:3b"
    openai_model: str | None = None
    anthropic_model: str | None = None
    gemini_model: str | None = None
    perplexity_model: str | None = None
    ai_daily_budget_usd: float = 5.0
    ai_timeout_seconds: float = 60.0
    council_max_cost_usd: float = 0.5

    # Market data and news
    market_data_provider: str = "auto"
    market_data_providers: tuple[str, ...] = DEFAULT_MARKET_DATA_PROVIDERS
    market_data_stale_seconds: int = 300
    market_data_timeout_seconds: float = 8.0
    simulation_enabled: bool = False
    #: Upstox allows its data to be used privately only. Setting this confirms private use and closes
    #: registration once the first account exists.
    upstox_private_use: bool = False
    alpha_vantage_api_key: str | None = None
    twelve_data_api_key: str | None = None
    #: Read the official news feeds of central banks, SEBI, and the US statistics office.
    news_sources: bool = True

    # Background worker
    worker_enabled: bool = True
    worker_interval_seconds: float = 15.0

    # Paper trading. New accounts start with these; existing accounts keep their own currency.
    paper_starting_balance: float = 1_000_000.0
    paper_account_currency: str = "INR"
    jurisdiction: str = "IN"
    #: Operator overrides of the platform risk limits, as JSON. Users can only make limits stricter.
    risk_policy_json: str = ""

    # Observability
    log_level: str = "INFO"
    log_json: bool = False
    metrics_token: str | None = None

    # Real-money orders. The switch permits an owner to authorize them; by itself it sends nothing. The two ceilings,
    # in the account's currency, bound every authorization.
    live_trading_enabled: bool = False
    live_max_order_value: float = 50_000.0
    live_max_day_value: float = 200_000.0

    def __post_init__(self) -> None:
        if not isinstance(self.live_trading_enabled, bool):
            raise ConfigurationError("live_trading_enabled must be true or false.")
        for name, value in (
            ("APEX_LIVE_MAX_ORDER_VALUE", self.live_max_order_value),
            ("APEX_LIVE_MAX_DAY_VALUE", self.live_max_day_value),
        ):
            if not 1.0 <= value <= 10_000_000.0:
                raise ConfigurationError(f"{name} must be between 1 and 10,000,000.")
        if self.live_max_order_value > self.live_max_day_value:
            raise ConfigurationError("APEX_LIVE_MAX_ORDER_VALUE cannot be above APEX_LIVE_MAX_DAY_VALUE.")
        if len(self.encryption_key) != 32:
            raise ConfigurationError("AES-256-GCM encryption_key must be exactly 32 bytes.")
        if self.env in _STRICT_ENVIRONMENTS:
            if len(self.secret_key) < 32 or _looks_like_placeholder(self.secret_key):
                raise ConfigurationError(
                    "APEX_SECRET_KEY must be a real random value of at least 32 characters in "
                    'staging and production. Create one with: python -c "import secrets; print(secrets.token_hex(32))"'
                )
            if self.simulation_enabled and self.env == "production":
                raise ConfigurationError("Simulated market data cannot be enabled in production.")
            if "*" in self.cors_origins:
                raise ConfigurationError("APEX_CORS_ORIGINS cannot be '*' in staging or production.")
        if self.max_upload_bytes <= 0 or self.max_upload_bytes > 25 * 1024 * 1024:
            raise ConfigurationError("max_upload_bytes must be between 1 byte and 25 MB.")
        if not 1_000_000 <= self.max_image_pixels <= 100_000_000:
            raise ConfigurationError("max_image_pixels must be between 1,000,000 and 100,000,000.")
        if self.session_ttl_minutes < 1 or self.rate_limit_per_minute < 1:
            raise ConfigurationError("Session lifetime and rate limit must be positive.")
        if self.market_data_stale_seconds < 1:
            raise ConfigurationError("market_data_stale_seconds must be positive.")
        if self.ai_daily_budget_usd < 0 or self.council_max_cost_usd < 0:
            raise ConfigurationError("ai_daily_budget_usd and council_max_cost_usd cannot be negative.")
        if not 0 <= self.backups_kept <= 90:
            raise ConfigurationError("backups_kept must be from 0 to 90.")
        if self.worker_interval_seconds < 1:
            raise ConfigurationError("worker_interval_seconds must be at least 1.")
        if not 100.0 <= self.paper_starting_balance <= 10_000_000_000.0:
            raise ConfigurationError("paper_starting_balance is outside the supported range.")
        for entry in self.trusted_proxies:
            try:
                ipaddress.ip_network(entry, strict=False)
            except ValueError as exc:
                raise ConfigurationError(f"'{entry}' in APEX_TRUSTED_PROXIES is not an IP or CIDR.") from exc
        object.__setattr__(self, "database_url", normalize_database_url(self.database_url))

    @property
    def is_strict(self) -> bool:
        """True where weak or missing secrets are refused."""
        return self.env in _STRICT_ENVIRONMENTS

    def secret_values(self) -> list[str]:
        """Every secret that is set, for the log redactor."""
        return [v for name in _SECRET_FIELDS if isinstance(v := getattr(self, name, None), str) and v]

    def redacted(self) -> dict[str, Any]:
        """Settings safe to log: secrets are reported only as set or not set."""
        out: dict[str, Any] = {}
        for item in fields(self):
            value = getattr(self, item.name)
            if item.name in _SECRET_FIELDS or item.name == "metrics_token":
                out[item.name] = "set" if value else "not set"
            elif item.name == "database_url":
                out[item.name] = _redact_url(str(value))
            elif isinstance(value, Path):
                out[item.name] = str(value)
            else:
                out[item.name] = value
        return out

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        src = current_names(os.environ if environ is None else environ)

        def get(name: str, default: str = "") -> str:
            return src.get(name, default)

        def get_int(name: str, default: int) -> int:
            raw = get(name).strip()
            if not raw:
                return default
            try:
                return int(raw)
            except ValueError as exc:
                raise ConfigurationError(f"{name} must be a whole number, not '{raw}'.") from exc

        def get_float(name: str, default: float) -> float:
            raw = get(name).strip()
            if not raw:
                return default
            try:
                return float(raw)
            except ValueError as exc:
                raise ConfigurationError(f"{name} must be a number, not '{raw}'.") from exc

        def get_bool(name: str, default: bool) -> bool:
            raw = get(name).strip()
            return default if not raw else _parse_bool(name, raw)

        raw_env = get("APEX_ENV", "development").strip().lower()
        if raw_env not in ("development", "staging", "production", "test"):
            raise ConfigurationError(f"Unsupported APEX_ENV: {raw_env}")
        env: EnvironmentName = raw_env  # type: ignore[assignment]
        strict = env in _STRICT_ENVIRONMENTS

        data_dir = Path(get("APEX_DATA_DIR") or "./data")

        secret_key = get("APEX_SECRET_KEY").strip()
        if not secret_key:
            if strict:
                raise ConfigurationError("APEX_SECRET_KEY is required in staging and production.")
            secret_key = _load_or_create_local_secret(data_dir / "keys" / "session.key").hex()

        encoded_key = get("APEX_ENCRYPTION_KEY_B64").strip()
        if encoded_key:
            encryption_key = _decode_encryption_key(encoded_key)
        elif strict:
            raise ConfigurationError(
                "APEX_ENCRYPTION_KEY_B64 is required in staging and production. Without a fixed key, "
                "stored screenshots become unreadable after every restart."
            )
        else:
            encryption_key = _load_or_create_local_secret(data_dir / "keys" / "storage.key")

        provider_alias = get("APEX_MARKET_DATA_PROVIDER", "auto").strip() or "auto"
        provider_list = _split_csv(get("APEX_MARKET_DATA_PROVIDERS"))
        if not provider_list:
            provider_list = DEFAULT_MARKET_DATA_PROVIDERS
            if provider_alias not in ("auto", "deterministic_forex_fixture", "simulated"):
                provider_list = (provider_alias, *(p for p in provider_list if p != provider_alias))
        jurisdiction = (get("APEX_JURISDICTION") or "IN").upper()
        account_currency = (get("APEX_PAPER_ACCOUNT_CURRENCY") or ("INR" if jurisdiction == "IN" else "USD")).upper()
        simulation = get_bool("APEX_SIMULATION_ENABLED", provider_alias in ("deterministic_forex_fixture", "simulated"))

        return cls(
            env=env,
            app_name=get("APEX_APP_NAME") or APP_NAME,
            host=get("APEX_HOST") or "127.0.0.1",
            port=get_int("APEX_PORT", 8000),
            database_url=get("APEX_DATABASE_URL") or sqlite_url(database_file(data_dir)),
            data_dir=data_dir,
            storage_dir=Path(get("APEX_STORAGE_DIR") or data_dir / "uploads"),
            auto_create_schema=get_bool("APEX_AUTO_CREATE_SCHEMA", not strict),
            secret_key=secret_key,
            encryption_key=encryption_key,
            cors_origins=_split_csv(get("APEX_CORS_ORIGINS", "http://localhost:3000,http://localhost:8000")),
            allowed_hosts=_split_csv(get("APEX_ALLOWED_HOSTS")),
            trusted_proxies=_split_csv(get("APEX_TRUSTED_PROXIES")),
            session_ttl_minutes=get_int("APEX_SESSION_TTL_MINUTES", 480),
            rate_limit_per_minute=get_int("APEX_RATE_LIMIT_PER_MINUTE", 120),
            login_max_failures=get_int("APEX_LOGIN_MAX_FAILURES", 5),
            login_lockout_seconds=get_int("APEX_LOGIN_LOCKOUT_SECONDS", 900),
            registration_open=get_bool("APEX_REGISTRATION_OPEN", not strict),
            max_upload_bytes=get_int("APEX_MAX_UPLOAD_BYTES", 10 * 1024 * 1024),
            max_image_pixels=get_int("APEX_MAX_IMAGE_PIXELS", 40_000_000),
            data_retention_days=get_int("APEX_DATA_RETENTION_DAYS", 90),
            backups_kept=get_int("APEX_BACKUPS_KEPT", 7),
            ai_primary_provider=get("APEX_AI_PRIMARY_PROVIDER") or "deterministic_local",
            openai_api_key=get("APEX_OPENAI_API_KEY") or None,
            anthropic_api_key=get("APEX_ANTHROPIC_API_KEY") or None,
            gemini_api_key=get("APEX_GEMINI_API_KEY") or None,
            perplexity_api_key=get("APEX_PERPLEXITY_API_KEY") or None,
            ollama_base_url=get("APEX_OLLAMA_BASE_URL") or "http://127.0.0.1:11434",
            ollama_model=get("APEX_OLLAMA_MODEL") or "llama3.2:3b",
            openai_model=get("APEX_OPENAI_MODEL") or None,
            anthropic_model=get("APEX_ANTHROPIC_MODEL") or None,
            gemini_model=get("APEX_GEMINI_MODEL") or None,
            perplexity_model=get("APEX_PERPLEXITY_MODEL") or None,
            ai_daily_budget_usd=get_float("APEX_AI_DAILY_BUDGET_USD", 5.0),
            ai_timeout_seconds=get_float("APEX_AI_TIMEOUT_SECONDS", 60.0),
            council_max_cost_usd=get_float("APEX_COUNCIL_MAX_COST_USD", 0.5),
            market_data_provider=provider_alias,
            market_data_providers=provider_list,
            market_data_stale_seconds=get_int("APEX_MARKET_DATA_STALE_SECONDS", 300),
            market_data_timeout_seconds=get_float("APEX_MARKET_DATA_TIMEOUT_SECONDS", 8.0),
            simulation_enabled=simulation,
            upstox_private_use=get_bool("APEX_UPSTOX_PRIVATE_USE_ACK", False),
            alpha_vantage_api_key=get("APEX_ALPHA_VANTAGE_API_KEY") or None,
            twelve_data_api_key=get("APEX_TWELVE_DATA_API_KEY") or None,
            news_sources=get_bool("APEX_NEWS_SOURCES", True),
            worker_enabled=get_bool("APEX_WORKER_ENABLED", True),
            worker_interval_seconds=get_float("APEX_WORKER_INTERVAL_SECONDS", 15.0),
            paper_starting_balance=get_float(
                "APEX_PAPER_STARTING_BALANCE", 1_000_000.0 if account_currency == "INR" else 10_000.0
            ),
            paper_account_currency=account_currency,
            jurisdiction=jurisdiction,
            risk_policy_json=get("APEX_RISK_POLICY"),
            log_level=(get("APEX_LOG_LEVEL") or "INFO").upper(),
            log_json=get_bool("APEX_LOG_JSON", strict),
            metrics_token=get("APEX_METRICS_TOKEN") or None,
            live_trading_enabled=get_bool("APEX_LIVE_TRADING_ENABLED", False),
            live_max_order_value=get_float("APEX_LIVE_MAX_ORDER_VALUE", 50_000.0),
            live_max_day_value=get_float("APEX_LIVE_MAX_DAY_VALUE", 200_000.0),
        )


def _redact_url(url: str) -> str:
    """Hide credentials in a database URL."""
    if "@" not in url or "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    _, host = rest.rsplit("@", 1)
    return f"{scheme}://***@{host}"
