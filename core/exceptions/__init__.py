"""Domain exception hierarchy.

Every error raised on purpose by the platform derives from :class:`JarvisError` and carries a stable
machine-readable ``code``. The API layer maps codes to HTTP statuses in one place (``apps/api/errors.py``),
so services never need to know about HTTP.
"""

from __future__ import annotations


class JarvisError(Exception):
    """Base exception for all domain errors."""

    def __init__(self, message: str, code: str = "JARVIS_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class ConfigurationError(JarvisError):
    """Invalid or unsafe runtime configuration."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="CONFIGURATION_ERROR")


class SecurityError(JarvisError):
    """Authentication, authorization, or input security violation."""

    def __init__(self, message: str, code: str = "SECURITY_ERROR") -> None:
        super().__init__(message, code=code)


class PermissionDeniedError(SecurityError):
    """The caller is authenticated but lacks the scope, role, or agent permission for the action."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="PERMISSION_DENIED")


class RateLimitExceededError(SecurityError):
    """Client exceeded request rate limit."""

    def __init__(self, message: str = "Rate limit exceeded", retry_after_seconds: int = 60) -> None:
        super().__init__(message, code="RATE_LIMIT_EXCEEDED")
        self.retry_after_seconds = retry_after_seconds


class ImageValidationError(JarvisError):
    """Uploaded image failed safety, type, size, or integrity validation."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="IMAGE_VALIDATION_ERROR")


class NotFoundError(JarvisError):
    """A requested record does not exist or is not visible to the caller."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="NOT_FOUND")


class ConflictError(JarvisError):
    """The request conflicts with the current state of a record."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="CONFLICT")


class InvalidRequestError(JarvisError):
    """The request is well-formed but asks for something the platform cannot do."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="INVALID_REQUEST")


class InsufficientDataError(JarvisError):
    """Not enough valid historical candles or data to compute reliable metrics."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="INSUFFICIENT_DATA")


class DataQualityError(JarvisError):
    """Market data failed validation (impossible prices, duplicates, disorder, or corruption)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="DATA_QUALITY_ERROR")


class StaleMarketDataError(JarvisError):
    """Market data exceeded configured freshness threshold."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="STALE_MARKET_DATA")


class RiskRejectionError(JarvisError):
    """Independent Risk Authority rejected a paper trade or action."""

    def __init__(self, message: str, reasons: list[str] | None = None, order_id: str | None = None) -> None:
        super().__init__(message, code="RISK_REJECTED")
        self.reasons = reasons or [message]
        self.order_id = order_id


class LiveTradingDisabledError(SecurityError):
    """Attempted to invoke real-money execution while live trading is locked off."""

    def __init__(self) -> None:
        super().__init__(
            "Real-money trading is disabled in this build of JARVIS TRADER. Only paper trading is available.",
            code="LIVE_TRADING_DISABLED",
        )


class ProviderUnavailableError(JarvisError):
    """An external AI or market-data provider is unavailable or unconfigured."""

    def __init__(self, message: str, code: str = "PROVIDER_UNAVAILABLE") -> None:
        super().__init__(message, code=code)


class NoMarketDataError(ProviderUnavailableError):
    """No real price is available for an instrument.

    The platform raises this instead of inventing a price. ``attempts`` records what each provider said.
    """

    def __init__(self, message: str, attempts: list[dict[str, str]] | None = None) -> None:
        super().__init__(message, code="NO_MARKET_DATA")
        self.attempts = attempts or []


class MissingFxRateError(ProviderUnavailableError):
    """A profit, loss, or exposure needs a currency conversion that no source can supply."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="MISSING_FX_RATE")


class BudgetExceededError(JarvisError):
    """A spend or resource budget would be exceeded."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="BUDGET_EXCEEDED")
