"""Codes of an authenticator app: the published test values, and that each code works once."""

from __future__ import annotations

import base64
import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from core.configuration.settings import Settings
from core.exceptions import (
    ApexError,
    ConflictError,
    NotFoundError,
    RateLimitExceededError,
    SecurityError,
    StepUpRequiredError,
)
from core.observability.logging import configure_logging, redact
from core.security import totp
from infrastructure.database.models import AuditLogRecord, SecondFactorRecord
from services.accounts.service import AccountService
from tests.support.database import memory_database
from tests.support.market import Clock

#: RFC 6238, appendix B. The standard prints eight digits, and an authenticator app shows the last six.
KEY = b"12345678901234567890"
PUBLISHED = [
    (59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"), (1234567890, "89005924"),
    (2000000000, "69279037"), (20000000000, "65353130"),
]  # fmt: skip
NOW = datetime(2026, 6, 10, 5, 30, tzinfo=UTC)
PASSWORD = "correct horse battery"  # noqa: S105


@pytest.mark.parametrize(("seconds", "eight"), PUBLISHED)
def test_the_codes_are_the_ones_the_standard_prints(seconds: int, eight: str) -> None:
    assert totp.code_at(KEY, seconds // 30) == eight[-6:]


def test_a_code_works_for_a_short_time_and_once() -> None:
    step = int(NOW.timestamp()) // 30
    code = totp.code_at(KEY, step)
    assert totp.matching_step(KEY, code, NOW) == step
    assert totp.matching_step(KEY, f"{code[:3]} {code[3:]}", NOW) == step
    assert totp.matching_step(KEY, code, NOW + timedelta(seconds=30)) == step
    assert totp.matching_step(KEY, code, NOW + timedelta(seconds=60)) is None
    assert totp.matching_step(KEY, code, NOW, after=step) is None
    for bad in ("", "12345", "1234567", "abcdef", "１２３４５６", "-12345"):
        assert totp.matching_step(KEY, bad, NOW) is None


def test_the_picture_says_what_an_authenticator_app_expects() -> None:
    address = urlsplit(totp.setup_address(KEY, "someone@example.test", "APEX-QUANTUM"))
    query = parse_qs(address.query)
    assert (address.scheme, address.netloc) == ("otpauth", "totp")
    assert base64.b32decode(query["secret"][0]) == KEY and query["issuer"] == ["APEX-QUANTUM"]
    assert address.path == "/APEX-QUANTUM:someone%40example.test"
    assert len(totp.new_secret()) == 20 and totp.new_secret() != totp.new_secret()


class House:
    def __init__(self) -> None:
        self.clock = Clock(NOW)
        self.db = memory_database()
        self.service = AccountService(self.db, Settings(env="test"), clock=self.clock)
        self.user = self.service.register("owner@example.test", PASSWORD).id
        self.secret = b""

    def set_up(self) -> None:
        made = self.service.start_second_factor(self.user, PASSWORD, "here")
        self.secret = base64.b32decode(made["secret"])
        self.service.confirm_second_factor(self.user, self.code(), "here")

    def code(self) -> str:
        self.clock.advance(seconds=30)
        return totp.code_at(self.secret, int(self.clock.now.timestamp()) // 30)


def test_the_password_is_enough_until_an_app_is_set_up_and_never_after() -> None:
    house = House()
    assert house.service.step_up(house.user, PASSWORD, "", "here") == "password"
    house.set_up()
    with pytest.raises(StepUpRequiredError, match="current code"):
        house.service.step_up(house.user, PASSWORD, "", "here")
    code = house.code()
    assert house.service.step_up(house.user, PASSWORD, code, "here") == "password_and_code"
    with pytest.raises(StepUpRequiredError, match="works once"):
        house.service.step_up(house.user, PASSWORD, code, "here")
    with pytest.raises(StepUpRequiredError, match="Enter your password"):
        house.service.step_up(house.user, "", house.code(), "here")
    with pytest.raises(SecurityError):
        house.service.step_up(house.user, "wrong password", house.code(), "here")


def test_a_setup_that_was_not_finished_changes_nothing() -> None:
    house = House()
    house.service.start_second_factor(house.user, PASSWORD, "here")
    assert house.service.second_factor(house.user)["enabled"] is False
    assert house.service.step_up(house.user, PASSWORD, "", "here") == "password"
    with pytest.raises(StepUpRequiredError, match="not right"):
        house.service.confirm_second_factor(house.user, "000000", "here")
    with pytest.raises(NotFoundError):
        House().service.confirm_second_factor("nobody", "000000", "here")


def test_guessing_codes_is_stopped() -> None:
    house = House()
    house.set_up()
    refusals = []
    for number in range(12):
        with pytest.raises(ApexError) as caught:
            house.service.step_up(house.user, PASSWORD, f"{number:06d}", "here")
        refusals.append(caught.value.code)
    assert refusals[0] == "STEP_UP_REQUIRED" and refusals[-1] == "RATE_LIMIT_EXCEEDED"
    # Even the right code has to wait now.
    with pytest.raises(RateLimitExceededError):
        house.service.step_up(house.user, PASSWORD, house.code(), "here")


def test_the_key_is_stored_encrypted_and_only_for_its_owner() -> None:
    house = House()
    house.set_up()
    with house.db.read_session() as db:
        blob = db.get_one(SecondFactorRecord, house.user).secret_blob
        events = [e.event_type for e in db.query(AuditLogRecord).all()]
    assert house.secret not in blob and "SECOND_FACTOR_ON" in events
    other = house.service.register("other@example.test", PASSWORD, force=True).id
    with house.db.session() as db:
        db.add(SecondFactorRecord(user_id=other, secret_blob=blob, confirmed_at=house.clock.now))
    # A row copied to someone else cannot be opened, so it can never prove anything.
    with pytest.raises(Exception, match=r"(?i)decrypt|integrity|tag|failed"):
        house.service.step_up(other, PASSWORD, house.code(), "here")


def test_a_second_setup_cannot_replace_a_working_app_and_the_operator_can_clear_a_lost_one() -> None:
    house = House()
    house.set_up()
    with pytest.raises(ConflictError, match="already set up"):
        house.service.start_second_factor(house.user, PASSWORD, "here")
    assert house.service.clear_second_factor(house.user) is True
    assert house.service.clear_second_factor(house.user) is False
    assert house.service.step_up(house.user, PASSWORD, "", "here") == "password"


def test_an_api_key_of_this_application_never_reaches_a_log(capsys: pytest.CaptureFixture[str]) -> None:
    key = "jrv_" + "A1b2C3d4" * 5
    assert redact(f"request with {key} failed") == "request with [REDACTED] failed"
    configure_logging("INFO", as_json=True)
    logging.getLogger("services.example").warning("call_failed", extra={"detail": f"header {key}"})
    assert key not in capsys.readouterr().err
