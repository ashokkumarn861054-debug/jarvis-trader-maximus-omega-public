"""One place that turns domain errors into HTTP responses."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from core.exceptions import (
    ApexError,
    BrokerCannotError,
    BrokerRejectedError,
    BrokerSignInError,
    BudgetExceededError,
    ConfigurationError,
    ConflictError,
    DataQualityError,
    ImageValidationError,
    InsufficientDataError,
    InvalidRequestError,
    LiveTradingDisabledError,
    NoMarketDataError,
    NotFoundError,
    OrderRefusedError,
    PermissionDeniedError,
    ProviderUnavailableError,
    RateLimitExceededError,
    RiskRejectionError,
    SecurityError,
    StaleMarketDataError,
    StepUpRequiredError,
)
from core.observability import get_logger

log = get_logger(__name__)

#: Checked in order, so subclasses come before their parents.
_STATUS: tuple[tuple[type[ApexError], int], ...] = (
    (LiveTradingDisabledError, 403),
    (StepUpRequiredError, 403),
    (PermissionDeniedError, 403),
    (RateLimitExceededError, 429),
    (SecurityError, 401),
    (NotFoundError, 404),
    (ConflictError, 409),
    (StaleMarketDataError, 409),
    (RiskRejectionError, 422),
    (OrderRefusedError, 422),
    (InsufficientDataError, 422),
    (DataQualityError, 422),
    (ImageValidationError, 400),
    (InvalidRequestError, 400),
    (BudgetExceededError, 429),
    # Not 401: that would sign the person out of this application.
    (BrokerSignInError, 409),
    (BrokerRejectedError, 422),
    (BrokerCannotError, 400),
    (ProviderUnavailableError, 503),
    (ConfigurationError, 500),
)

#: Security errors about the content of a request, not about who sent it.
_CODE_STATUS = {
    # An error code, not a password.
    "WEAK_PASSWORD": 422,  # nosec B105
    "PATH_TRAVERSAL": 400,
    "SSRF_BLOCKED": 400,
    "PAYLOAD_TOO_LARGE": 413,
}


def status_for(exc: ApexError) -> int:
    if exc.code in _CODE_STATUS:
        return _CODE_STATUS[exc.code]
    return next((status for kind, status in _STATUS if isinstance(exc, kind)), 400)


def error_body(exc: ApexError) -> dict[str, Any]:
    body: dict[str, Any] = {"error": exc.code, "detail": exc.message}
    if isinstance(exc, RiskRejectionError):
        body["reasons"] = exc.reasons
        body["order_id"] = exc.order_id
    if isinstance(exc, OrderRefusedError):
        body["codes"] = exc.codes
        body["reasons"] = exc.reasons
        body["order_id"] = exc.order_id
    if isinstance(exc, NoMarketDataError):
        body["attempts"] = exc.attempts
    return body


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApexError)
    async def _domain(_request: Request, exc: ApexError) -> JSONResponse:
        status = status_for(exc)
        headers: dict[str, str] = {}
        if isinstance(exc, RateLimitExceededError):
            headers["Retry-After"] = str(exc.retry_after_seconds)
        if status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        if status >= 500 and not isinstance(exc, ProviderUnavailableError):
            log.error("request_failed", extra={"code": exc.code})
        return JSONResponse(status_code=status, content=error_body(exc), headers=headers)

    @app.exception_handler(HTTPException)
    async def _http(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": f"HTTP_{exc.status_code}", "detail": str(exc.detail)},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # The rejected input is left out, because it can hold a password.
        fields = [
            {
                "field": ".".join(str(part) for part in error["loc"][1:]) or str(error["loc"][0]),
                "problem": "There is no field with this name" if error["type"] == "extra_forbidden" else error["msg"],
            }
            for error in exc.errors()[:20]
        ]
        detail = "; ".join(f"{f['field']}: {f['problem']}" for f in fields[:5])
        return JSONResponse(status_code=422, content={"error": "VALIDATION_ERROR", "detail": detail, "fields": fields})
