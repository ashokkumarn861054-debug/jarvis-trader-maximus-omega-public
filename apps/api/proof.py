"""Asking again who is there, before something that matters."""

from __future__ import annotations

from fastapi import Request
from pydantic import Field

from apps.api.body import Body
from apps.api.deps import caller_address, get_container
from services.accounts.permissions import Principal


class Proof(Body):
    """The password, and the current code of the authenticator app once one is set up."""

    password: str = Field(default="", max_length=1024)
    code: str = Field(default="", max_length=12)


def prove(request: Request, caller: Principal, given: Proof) -> str:
    """Raises ``STEP_UP_REQUIRED`` when something is missing or wrong. Returns how the person proved it."""
    return get_container(request).accounts.step_up(
        caller.user_id, given.password, given.code, caller_address(request)
    )  # fmt: skip
