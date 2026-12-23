"""Domain exception hierarchy for JARVIS TRADER — MAXIMUS OMEGA 3.3.0."""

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


class RateLimitExceededError(SecurityError):
    """Client exceeded request rate limit."""

    def __init__(self, message: str = "Rate limit exceeded") -> None:
        super().__init__(message, code="RATE_LIMIT_EXCEEDED")


class ImageValidationError(JarvisError):
    """Uploaded image failed safety, type, size, or integrity validation."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="IMAGE_VALIDATION_ERROR")


class InsufficientDataError(JarvisError):
    """Not enough valid historical candles or data to compute reliable metrics."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="INSUFFICIENT_DATA")


class StaleMarketDataError(JarvisError):
    """Market data exceeded configured freshness threshold."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="STALE_MARKET_DATA")


class RiskRejectionError(JarvisError):
    """Independent Risk Authority rejected a demo trade or action."""

    def __init__(self, message: str, reasons: list[str] | None = None) -> None:
        super().__init__(message, code="RISK_REJECTED")
        self.reasons = reasons or [message]


class LiveTradingDisabledError(SecurityError):
    """Attempted to invoke real-money execution while live trading is locked off."""

    def __init__(self) -> None:
        super().__init__(
            "Real-money live trading is permanently disabled in JARVIS TRADER 3.3.0.",
            code="LIVE_TRADING_DISABLED",
        )


class ProviderUnavailableError(JarvisError):
    """External AI or market-data provider is unavailable or unconfigured."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="PROVIDER_UNAVAILABLE")
