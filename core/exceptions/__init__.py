"""Domain exception hierarchy.

Every error raised on purpose by the platform derives from :class:`ApexError` and carries a stable
machine-readable ``code``. The API layer maps codes to HTTP statuses in one place (``apps/api/errors.py``),
so services never need to know about HTTP.
"""

from __future__ import annotations


class ApexError(Exception):
    """Base exception for all domain errors."""

    def __init__(self, message: str, code: str = "APEX_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class ConfigurationError(ApexError):
    """Invalid or unsafe runtime configuration."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="CONFIGURATION_ERROR")


class SecurityError(ApexError):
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


class ImageValidationError(ApexError):
    """Uploaded image failed safety, type, size, or integrity validation."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="IMAGE_VALIDATION_ERROR")


class NotFoundError(ApexError):
    """A requested record does not exist or is not visible to the caller."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="NOT_FOUND")


class ConflictError(ApexError):
    """The request conflicts with the current state of a record."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="CONFLICT")


class InvalidRequestError(ApexError):
    """The request is well-formed but asks for something the platform cannot do."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="INVALID_REQUEST")


class InsufficientDataError(ApexError):
    """Not enough valid historical candles or data to compute reliable metrics."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="INSUFFICIENT_DATA")


class DataQualityError(ApexError):
    """Market data failed validation (impossible prices, duplicates, disorder, or corruption)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="DATA_QUALITY_ERROR")


class StaleMarketDataError(ApexError):
    """Market data exceeded configured freshness threshold."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="STALE_MARKET_DATA")


class RiskRejectionError(ApexError):
    """Independent Risk Authority rejected a paper trade or action."""

    def __init__(self, message: str, reasons: list[str] | None = None, order_id: str | None = None) -> None:
        super().__init__(message, code="RISK_REJECTED")
        self.reasons = reasons or [message]
        self.order_id = order_id


class LiveTradingDisabledError(SecurityError):
    """Attempted to invoke real-money execution where it is locked off."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "Real-money trading is off. Paper trading is available, and only the owner can turn on more than that.",
            code="LIVE_TRADING_DISABLED",
        )


class StepUpRequiredError(SecurityError):
    """The caller is signed in, but this step needs the password again, or the code of the second step."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="STEP_UP_REQUIRED")


class OrderRefusedError(ApexError):
    """The order gateway refused an order. ``codes`` names every check that failed."""

    def __init__(self, message: str, *, codes: list[str], reasons: list[str], order_id: str | None = None) -> None:
        super().__init__(message, code="ORDER_REFUSED")
        self.codes = codes
        self.reasons = reasons
        self.order_id = order_id


class ProviderUnavailableError(ApexError):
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


class BudgetExceededError(ApexError):
    """A spend or resource budget would be exceeded."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="BUDGET_EXCEEDED")


class BrokerError(ProviderUnavailableError):
    """A broker could not be reached, or it answered with something that cannot be used."""

    def __init__(self, message: str, code: str = "BROKER_UNAVAILABLE") -> None:
        super().__init__(message, code=code)


class BrokerSignInError(BrokerError):
    """The broker no longer accepts the stored sign-in. Most brokers end it every night."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="BROKER_SIGN_IN_NEEDED")


class BrokerCannotError(BrokerError):
    """This broker's interface has no such function."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="BROKER_CANNOT")


class BrokerRejectedError(BrokerError):
    """The broker answered and refused. Nothing was placed."""

    def __init__(self, message: str, broker_code: str = "") -> None:
        super().__init__(message, code="BROKER_REJECTED")
        self.broker_code = broker_code


class BrokerNotSentError(BrokerError):
    """The request certainly did not reach the broker, so nothing was placed."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="BROKER_NOT_REACHED")


class BrokerUncertainError(BrokerError):
    """The request may or may not have reached the broker. It must be looked up, and never simply repeated."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="BROKER_UNCERTAIN")
