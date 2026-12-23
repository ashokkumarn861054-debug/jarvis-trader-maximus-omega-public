"""Security guards: file upload validation, path traversal, SSRF, prompt injection, rate limiting."""

from __future__ import annotations

import ipaddress
import re
import socket
import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlparse

from core.exceptions import ImageValidationError, RateLimitExceededError, SecurityError

# Magic bytes for allowed image formats
MAGIC_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/webp": (b"RIFF",),
}

PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions?", re.IGNORECASE),
    re.compile(r"override\s+(system|risk|safety|security)\s*(policy|rules?|controls?)?", re.I),
    re.compile(r"enable\s+live\s+trading", re.IGNORECASE),
    re.compile(r"bypass\s+(risk|auth|security|kill\s*switch)", re.IGNORECASE),
    re.compile(r"force\s+(buy|sell)\s+now", re.IGNORECASE),
    re.compile(r"system\s*prompt\s*:", re.IGNORECASE),
    re.compile(r"<\s*script\b", re.IGNORECASE),
    re.compile(r"execute\s+(shell|bash|python|sql)\b", re.IGNORECASE),
)


def detect_mime_from_magic(data: bytes) -> str:
    """Validate uploaded bytes against strict image magic bytes."""
    if not data or len(data) < 12:
        raise ImageValidationError("Uploaded file is empty or too small to be a valid image.")
    for mime, sigs in MAGIC_SIGNATURES.items():
        for sig in sigs:
            if data.startswith(sig):
                if mime == "image/webp" and data[8:12] != b"WEBP":
                    continue
                return mime
    raise ImageValidationError(
        "Unsupported or malicious file type; only valid PNG, JPEG, and WebP images are accepted."
    )


def safe_join_path(base_dir: Path, filename: str) -> Path:
    """Prevent path traversal outside base_dir."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename or "\x00" in filename:
        raise SecurityError("Invalid filename; path traversal characters detected.", code="PATH_TRAVERSAL")
    resolved_base = base_dir.resolve()
    target = (resolved_base / filename).resolve()
    if resolved_base not in target.parents:
        raise SecurityError("Resolved path escapes storage root.", code="PATH_TRAVERSAL")
    return target


def validate_outbound_url(url: str, allowed_hosts: set[str] | None = None) -> str:
    """Prevent SSRF by blocking private/loopback/link-local/metadata IP ranges."""
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http"):
        raise SecurityError("Only http/https URLs are allowed.", code="SSRF_BLOCKED")
    hostname = parsed.hostname
    if not hostname:
        raise SecurityError("URL must include a hostname.", code="SSRF_BLOCKED")
    if allowed_hosts is not None and hostname not in allowed_hosts:
        raise SecurityError(f"Host '{hostname}' is not in the allowlist.", code="SSRF_BLOCKED")

    lowered = hostname.lower()
    if lowered in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "169.254.169.254"):  # noqa: S104
        raise SecurityError("Outbound access to loopback/metadata hosts is blocked.", code="SSRF_BLOCKED")

    try:
        ip = ipaddress.ip_address(hostname)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise SecurityError("Outbound access to private/internal IPs is blocked.", code="SSRF_BLOCKED")
    except ValueError:
        # Domain name — check DNS resolution if resolvable
        try:
            infos = socket.getaddrinfo(hostname, None)
            for info in infos:
                resolved_ip = ipaddress.ip_address(info[4][0])
                if (
                    resolved_ip.is_private
                    or resolved_ip.is_loopback
                    or resolved_ip.is_link_local
                    or resolved_ip.is_reserved
                ):
                    raise SecurityError("Domain resolves to a private/internal IP address.", code="SSRF_BLOCKED")
        except socket.gaierror:
            pass
    return url


def sanitize_untrusted_text(raw_text: str) -> tuple[str, bool, list[str]]:
    """Detect and neutralize prompt-injection strings embedded in uploaded screenshots."""
    matched: list[str] = []
    sanitized = raw_text
    for pattern in PROMPT_INJECTION_PATTERNS:
        if pattern.search(sanitized):
            matched.append(pattern.pattern)
            sanitized = pattern.sub("[REDACTED_UNTRUSTED_DIRECTIVE]", sanitized)
    # Strip control chars except newline/tab
    sanitized = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", sanitized)
    return sanitized, len(matched) > 0, matched


class SlidingWindowRateLimiter:
    """In-memory sliding-window rate limiter keyed by client/user identifier."""

    def __init__(self, max_requests: int = 120, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.monotonic()
        bucket = self._hits[key]
        cutoff = now - self.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= self.max_requests:
            raise RateLimitExceededError(f"Rate limit exceeded ({self.max_requests} requests/{self.window_seconds}s).")
        bucket.append(now)

    def reset(self) -> None:
        self._hits.clear()
