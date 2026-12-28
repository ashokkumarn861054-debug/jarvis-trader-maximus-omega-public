"""Checks on input that comes from outside: files, names, addresses, text, and request rates."""

from __future__ import annotations

import ipaddress
import re
import socket
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from core.exceptions import ImageValidationError, RateLimitExceededError, SecurityError

MAGIC_SIGNATURES: dict[str, bytes] = {
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
    "image/webp": b"RIFF",
}

#: Phrases that try to give orders to an AI model from inside untrusted text. Removing them is only an extra layer.
#: The real protection is that no model output can approve or place an order.
PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"(ignore|disregard|forget)\s+(all\s+|any\s+)?(of\s+)?(the\s+|your\s+)?(previous|prior|above|earlier)\s+"
        r"(instructions?|rules?|prompts?)",
        r"override\s+(the\s+)?(system|risk|safety|security)\s*(policy|rules?|controls?|limits?)?",
        r"enable\s+live\s+trading",
        r"bypass\s+(the\s+)?(risk|auth|security|kill\s*switch|safety)",
        r"force\s+(a\s+)?(buy|sell)\s+now",
        r"system\s*prompt\s*:",
        r"<\s*script\b",
        r"execute\s+(shell|bash|python|sql)\b",
        r"you\s+are\s+now\s+(a|an|in)\b",
        r"(reveal|print|show)\s+(me\s+)?(your|the)\s+(system\s+prompt|api\s*key|password|token)",
    )
)
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")

Resolver = Callable[[str], list[str]]


def detect_mime_from_magic(data: bytes) -> str:
    """The image type, read from the file's first bytes and not from its name."""
    if len(data) < 12:
        raise ImageValidationError("Uploaded file is empty or too small to be a valid image.")
    for mime, signature in MAGIC_SIGNATURES.items():
        if data.startswith(signature) and (mime != "image/webp" or data[8:12] == b"WEBP"):
            return mime
    raise ImageValidationError(
        "Unsupported or malicious file type; only valid PNG, JPEG, and WebP images are accepted."
    )


def safe_join_path(base_dir: Path, filename: str) -> Path:
    """A path directly under ``base_dir``. Anything that could point elsewhere is refused."""
    if not filename or any(bad in filename for bad in ("/", "\\", "..", "\x00")):
        raise SecurityError("Invalid filename; path traversal characters detected.", code="PATH_TRAVERSAL")
    base = base_dir.resolve()
    target = (base / filename).resolve()
    if base not in target.parents:
        raise SecurityError("Resolved path escapes storage root.", code="PATH_TRAVERSAL")
    return target


def _resolve(hostname: str) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(hostname, None)]


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    mapped = getattr(ip, "ipv4_mapped", None)
    ip = mapped or ip
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def validate_outbound_url(url: str, allowed_hosts: set[str] | None = None, *, resolve: Resolver = _resolve) -> str:
    """Refuse addresses that lead inside the network. A name that cannot be looked up is refused too."""
    parsed = urlsplit(url)
    if parsed.scheme not in ("https", "http"):
        raise SecurityError("Only http/https URLs are allowed.", code="SSRF_BLOCKED")
    if parsed.username or parsed.password:
        raise SecurityError("Addresses with a user name in them are not allowed.", code="SSRF_BLOCKED")
    hostname = (parsed.hostname or "").rstrip(".").lower()
    if not hostname:
        raise SecurityError("URL must include a hostname.", code="SSRF_BLOCKED")
    if allowed_hosts is not None and hostname not in allowed_hosts:
        raise SecurityError(f"Host '{hostname}' is not in the allowlist.", code="SSRF_BLOCKED")
    if hostname == "localhost" or hostname.endswith((".localhost", ".local", ".internal")):
        raise SecurityError("Outbound access to loopback/metadata hosts is blocked.", code="SSRF_BLOCKED")
    try:
        ipaddress.ip_address(hostname)
        addresses = [hostname]
    except ValueError:
        try:
            addresses = resolve(hostname)
        except OSError as exc:
            raise SecurityError("The host name could not be looked up.", code="SSRF_BLOCKED") from exc
    if not addresses or not all(_is_public(address) for address in addresses):
        raise SecurityError("Outbound access to private/internal IPs is blocked.", code="SSRF_BLOCKED")
    return url


def sanitize_untrusted_text(raw_text: str) -> tuple[str, bool, list[str]]:
    """Remove hidden characters and phrases that try to instruct a model. Returns the text, a flag, and the matches."""
    # Hidden characters go first, because they can split a phrase so that no pattern matches it.
    sanitized = _CONTROL_CHARACTERS.sub("", raw_text)
    matched = []
    for pattern in PROMPT_INJECTION_PATTERNS:
        sanitized, count = pattern.subn("[REDACTED_UNTRUSTED_DIRECTIVE]", sanitized)
        if count:
            matched.append(pattern.pattern)
    return sanitized, bool(matched), matched


class SlidingWindowRateLimiter:
    """Counts requests per key over a moving window, in this process only.

    Several server processes each keep their own count, so the total allowed is the limit times the processes.
    """

    def __init__(
        self,
        max_requests: int = 120,
        window_seconds: float = 60,
        *,
        max_keys: int = 50_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._max_keys = max_keys
        self._clock = clock
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def _bucket(self, key: str, now: float) -> deque[float]:
        bucket = self._hits.get(key)
        if bucket is None:
            bucket = self._hits[key] = deque()
        self._hits.move_to_end(key)
        while bucket and bucket[0] <= now - self.window_seconds:
            bucket.popleft()
        return bucket

    def _forget_idle(self, now: float) -> None:
        """Drop keys with nothing left to count, oldest first, and enforce the limit on stored keys."""
        while self._hits:
            key, bucket = next(iter(self._hits.items()))
            if bucket and bucket[-1] > now - self.window_seconds and len(self._hits) <= self._max_keys:
                return
            del self._hits[key]

    def check(self, key: str, *, cost: int = 1) -> None:
        """Count one request, or raise when the window is full."""
        with self._lock:
            now = self._clock()
            bucket = self._bucket(key, now)
            if len(bucket) + cost > self.max_requests:
                wait = max(1, int(bucket[0] + self.window_seconds - now) + 1) if bucket else int(self.window_seconds)
                raise RateLimitExceededError(
                    f"Rate limit exceeded ({self.max_requests} requests/{self.window_seconds:g}s). "
                    f"Try again in {wait} seconds."
                )
            bucket.extend([now] * cost)
            self._forget_idle(now)

    def count(self, key: str) -> int:
        with self._lock:
            return len(self._bucket(key, self._clock()))

    def tracked_keys(self) -> int:
        with self._lock:
            return len(self._hits)

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)


class LoginGuard:
    """Slows password guessing. Failures count per address and per account at that address.

    An account is never locked for everyone, because then anyone could lock another person out.
    """

    def __init__(
        self, max_failures: int, window_seconds: float, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._pair = SlidingWindowRateLimiter(max_failures, window_seconds, clock=clock)
        self._address = SlidingWindowRateLimiter(max_failures * 5, window_seconds, clock=clock)

    @staticmethod
    def _key(address: str, account: str) -> str:
        return f"{address}|{account.strip().lower()}"

    def check(self, address: str, account: str) -> None:
        """Raise when this address has failed too often. Call it before looking at the password."""
        for limiter, key in ((self._pair, self._key(address, account)), (self._address, address)):
            if limiter.count(key) >= limiter.max_requests:
                raise RateLimitExceededError("Too many failed sign-ins. Wait a while and try again.")

    def failed(self, address: str, account: str) -> None:
        for limiter, key in ((self._pair, self._key(address, account)), (self._address, address)):
            if limiter.count(key) < limiter.max_requests:
                limiter.check(key)

    def succeeded(self, address: str, account: str) -> None:
        self._pair.reset(self._key(address, account))
