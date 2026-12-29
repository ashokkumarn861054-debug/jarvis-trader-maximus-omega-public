"""Configuration: production refuses weak or missing secrets, and nothing switches real-money trading on."""

from __future__ import annotations

import base64
import os
from pathlib import Path

import pytest

from core.configuration.settings import Settings, normalize_database_url
from core.exceptions import ConfigurationError

KEY = base64.b64encode(bytes(range(32))).decode()
SECRET = "4f1d9b7c2a8e6035d7b1c9a4f8e20563"  # noqa: S105


def strict(**changes: str) -> dict[str, str]:
    return {"JARVIS_ENV": "production", "JARVIS_SECRET_KEY": SECRET, "JARVIS_ENCRYPTION_KEY_B64": KEY, **changes}


def test_production_starts_with_real_secrets_and_keeps_registration_closed() -> None:
    settings = Settings.from_env(strict())
    assert settings.encryption_key == bytes(range(32))
    assert settings.registration_open is False and settings.auto_create_schema is False
    assert settings.live_trading_enabled is False and settings.log_json is True


@pytest.mark.parametrize(
    ("changes", "complaint"),
    [
        ({"JARVIS_SECRET_KEY": ""}, "JARVIS_SECRET_KEY is required"),
        ({"JARVIS_SECRET_KEY": "too-short"}, "at least 32"),
        ({"JARVIS_SECRET_KEY": "replace-me-with-a-long-random-value-please"}, "real random value"),
        ({"JARVIS_SECRET_KEY": "a" * 64}, "real random value"),
        ({"JARVIS_ENCRYPTION_KEY_B64": ""}, "JARVIS_ENCRYPTION_KEY_B64 is required"),
        ({"JARVIS_ENCRYPTION_KEY_B64": "not base64!"}, "Invalid base64"),
        ({"JARVIS_ENCRYPTION_KEY_B64": base64.b64encode(b"short").decode()}, "exactly 32 bytes"),
        ({"JARVIS_SIMULATION_ENABLED": "true"}, "Simulated market data"),
        ({"JARVIS_CORS_ORIGINS": "*"}, "cannot be"),
        ({"JARVIS_LIVE_TRADING_ENABLED": "true"}, "cannot trade real money"),
        ({"JARVIS_PORT": "eighty"}, "whole number"),
        ({"JARVIS_WORKER_ENABLED": "maybe"}, "true or false"),
        ({"JARVIS_TRUSTED_PROXIES": "the-proxy"}, "not an IP"),
        ({"JARVIS_ENV": "qa"}, "Unsupported JARVIS_ENV"),
    ],
)
def test_a_bad_configuration_stops_the_start(changes: dict[str, str], complaint: str) -> None:
    with pytest.raises(ConfigurationError, match=complaint):
        Settings.from_env(strict(**changes))


def test_development_keeps_its_own_keys_between_restarts(tmp_path: Path) -> None:
    environ = {"JARVIS_DATA_DIR": str(tmp_path)}
    first, second = Settings.from_env(environ), Settings.from_env(environ)
    assert first.secret_key == second.secret_key and first.encryption_key == second.encryption_key
    if os.name != "nt":  # On Windows the folder decides who may read a file, and these bits say nothing.
        assert (tmp_path / "keys" / "storage.key").stat().st_mode & 0o077 == 0, "readable by the owner only"
    (tmp_path / "keys" / "storage.key").write_bytes(b"damaged")
    with pytest.raises(ConfigurationError, match="damaged"):
        Settings.from_env(environ)


def test_secrets_are_never_shown() -> None:
    settings = Settings.from_env(
        strict(
            JARVIS_ANTHROPIC_API_KEY="key-for-anthropic",
            JARVIS_DATABASE_URL="postgres://owner:password@db.internal/jarvis",
        )
    )
    shown = str(settings.redacted())
    for hidden in (SECRET, "key-for-anthropic", "password"):
        assert hidden not in shown
    assert settings.redacted()["anthropic_api_key"] == "set"
    assert settings.redacted()["openai_api_key"] == "not set"
    assert {SECRET, "key-for-anthropic"} <= set(settings.secret_values())


def test_hosted_database_addresses_are_accepted() -> None:
    assert normalize_database_url("postgres://u@h/db") == "postgresql+psycopg://u@h/db"
    assert normalize_database_url(" postgresql://u@h/db ") == "postgresql+psycopg://u@h/db"
    assert normalize_database_url("sqlite:///x.db") == "sqlite:///x.db"
