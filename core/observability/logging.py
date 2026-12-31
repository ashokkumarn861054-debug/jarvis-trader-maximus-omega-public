"""Structured logging with request correlation and secret redaction.

The redaction filter runs on every record, including those from libraries, so a key that reaches a log call
by accident (for example inside a provider URL in an exception message) is masked before it is written.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("apex_request_id", default=None)

MASK = "[REDACTED]"

_KEY_VALUE = re.compile(
    r"(?i)(\b(?:api[_-]?key|apikey|x-api-key|access[_-]?token|token|secret|password|passwd|authorization|"
    r"signature|account[_-]?id)\b[\"']?\s*[=:]\s*[\"']?)(?:bearer\s+)?([^\s\"'&,;}]{4,})"
)
_BEARER = re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]{8,}")
_VENDOR_KEYS = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|AIza[0-9A-Za-z_-]{20,}|j(?:rv|tr)_[A-Za-z0-9_-]{12,})")
_URL_CREDENTIALS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@")

_RESERVED = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName"}


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Mask credentials in free text. ``secrets`` are exact values to mask as well."""
    out = text
    for secret in secrets:
        if secret and len(secret) >= 6:
            out = out.replace(secret, MASK)
    out = _URL_CREDENTIALS.sub(rf"\1{MASK}@", out)
    out = _KEY_VALUE.sub(rf"\1{MASK}", out)
    out = _BEARER.sub(f"Bearer {MASK}", out)
    return _VENDOR_KEYS.sub(MASK, out)


class RedactionFilter(logging.Filter):
    """Mask secrets in messages and in string extras."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = tuple(s for s in secrets if s)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        cleaned = redact(message, self._secrets)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        for key, value in list(record.__dict__.items()):
            if key not in _RESERVED and isinstance(value, str):
                setattr(record, key, redact(value, self._secrets))
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line, for log collectors."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = tuple(s for s in secrets if s)

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = request_id_var.get()
        if request_id:
            payload["request_id"] = request_id
        for key, value in record.__dict__.items():
            if key not in _RESERVED and key not in payload:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = redact(self.formatException(record.exc_info), self._secrets)
        return json.dumps(payload, default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    """Readable format for a terminal."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
        self._secrets = tuple(s for s in secrets if s)

    def format(self, record: logging.LogRecord) -> str:
        facts = [f"{k}={v}" for k, v in record.__dict__.items() if k not in _RESERVED]
        reference = request_id_var.get()
        if reference:
            facts.append(f"reference={reference}")
        first, *rest = super().format(record).split("\n")
        return "\n".join([f"{first} {' '.join(facts)}".rstrip(), *rest])

    def formatException(self, ei: Any) -> str:
        return redact(super().formatException(ei), self._secrets)


def configure_logging(level: str = "INFO", *, as_json: bool = False, secrets: Iterable[str] = ()) -> None:
    """Install one redacting handler on the ``apex`` logger tree. Safe to call more than once."""
    known = tuple(secrets)
    logger = logging.getLogger("apex")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    stream = logging.StreamHandler(sys.stderr)
    stream.addFilter(RedactionFilter(known))
    stream.setFormatter(JsonFormatter(known) if as_json else TextFormatter(known))
    logger.addHandler(stream)
    logger.setLevel(getattr(logging, level, logging.INFO))
    logger.propagate = False
    # httpx logs full request URLs at INFO, and several data vendors take the key as a query parameter.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"apex.{name}")
