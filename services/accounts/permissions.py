"""Scopes and roles.

A scope is one kind of action. A role is the set of scopes a signed-in person has. An API key has the scopes
it was created with, never more than its owner has, and never the three that reach a broker, change accounts, or change
the system.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from core.exceptions import InvalidRequestError, PermissionDeniedError

READ = "read"
ANALYZE = "analyze"
DEMO = "demo"
BROKER = "broker"
MANAGE = "manage"
ADMIN = "admin"

SCOPES: dict[str, str] = {
    READ: "See prices, your paper account, alerts, reports, and history.",
    ANALYZE: "Run analyses, back-tests, agents, and imports.",
    DEMO: "Place, change, and close paper trades, and use the emergency stop.",
    BROKER: "Connect broker accounts, and prepare, confirm, change, and cancel orders there.",
    MANAGE: "Change your password, API keys, preferences, and risk limits, or delete your account.",
    ADMIN: "See everyone's audit events and manage other accounts.",
}

ROLES: dict[str, frozenset[str]] = {
    "viewer": frozenset({READ, MANAGE}),
    "trader": frozenset({READ, ANALYZE, DEMO, BROKER, MANAGE}),
    "admin": frozenset(SCOPES),
}

#: The only scopes an API key can hold. A program, an agent, or an AI application therefore never reaches a broker.
KEY_SCOPES: tuple[str, ...] = (READ, ANALYZE, DEMO)

Method = Literal["session", "cookie", "api_key"]


@dataclass(frozen=True)
class Principal:
    """The verified caller of one request."""

    user_id: str
    email: str
    role: str
    scopes: frozenset[str]
    method: Method
    key_id: str | None = None

    def require(self, scope: str) -> None:
        if scope not in self.scopes:
            who = "This API key" if self.method == "api_key" else f"The {self.role} role"
            raise PermissionDeniedError(f"{who} does not have the '{scope}' permission. {SCOPES[scope]}")


def role_scopes(role: str) -> frozenset[str]:
    """Scopes of a role. An unknown role in the database gets nothing."""
    return ROLES.get(role, frozenset())


def parse_key_scopes(requested: str | Iterable[str], role: str) -> tuple[str, ...]:
    """Check the scopes asked for on a new API key."""
    parts = requested.split(",") if isinstance(requested, str) else list(requested)
    wanted = {str(p).strip().lower() for p in parts if str(p).strip()}
    if not wanted:
        raise InvalidRequestError("Choose at least one permission for the API key.")
    for scope in sorted(wanted):
        if scope in (BROKER, MANAGE, ADMIN):
            raise PermissionDeniedError(f"An API key cannot have the '{scope}' permission.")
        if scope not in KEY_SCOPES:
            raise InvalidRequestError(f"Unknown permission '{scope[:40]}'. Choose from {', '.join(KEY_SCOPES)}.")
        if scope not in role_scopes(role):
            raise PermissionDeniedError(f"Your role does not have the '{scope}' permission, so a key cannot either.")
    return tuple(s for s in KEY_SCOPES if s in wanted)


def stored_key_scopes(stored: str, role: str) -> frozenset[str]:
    """What an existing key may do today. A demoted owner's keys lose power with them."""
    named = {part.strip().lower() for part in stored.split(",")}
    return frozenset(named & set(KEY_SCOPES) & role_scopes(role))
