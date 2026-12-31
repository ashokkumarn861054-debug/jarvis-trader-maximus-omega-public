"""Configuration: production refuses weak or missing secrets, and nothing switches real-money trading on."""

from __future__ import annotations

import base64
import os
from pathlib import Path

import pytest

from core.configuration.envfile import current_names, environment
from core.configuration.settings import Settings, normalize_database_url
from core.exceptions import ConfigurationError

KEY = base64.b64encode(bytes(range(32))).decode()
SECRET = "4f1d9b7c2a8e6035d7b1c9a4f8e20563"  # noqa: S105


def strict(**changes: str) -> dict[str, str]:
    return {"APEX_ENV": "production", "APEX_SECRET_KEY": SECRET, "APEX_ENCRYPTION_KEY_B64": KEY, **changes}


def test_only_the_operator_can_allow_real_money_and_only_by_name() -> None:
    assert Settings().live_trading_enabled is False
    assert Settings.from_env(strict()).live_trading_enabled is False
    allowed = Settings.from_env(strict(APEX_LIVE_TRADING_ENABLED="true", APEX_LIVE_MAX_ORDER_VALUE="1000"))
    assert allowed.live_trading_enabled is True and allowed.live_max_order_value == 1000.0


def test_production_starts_with_real_secrets_and_keeps_registration_closed() -> None:
    settings = Settings.from_env(strict())
    assert settings.encryption_key == bytes(range(32))
    assert settings.registration_open is False and settings.auto_create_schema is False
    assert settings.live_trading_enabled is False and settings.log_json is True


@pytest.mark.parametrize(
    ("changes", "complaint"),
    [
        ({"APEX_SECRET_KEY": ""}, "APEX_SECRET_KEY is required"),
        ({"APEX_SECRET_KEY": "too-short"}, "at least 32"),
        ({"APEX_SECRET_KEY": "replace-me-with-a-long-random-value-please"}, "real random value"),
        ({"APEX_SECRET_KEY": "a" * 64}, "real random value"),
        ({"APEX_ENCRYPTION_KEY_B64": ""}, "APEX_ENCRYPTION_KEY_B64 is required"),
        ({"APEX_ENCRYPTION_KEY_B64": "not base64!"}, "Invalid base64"),
        ({"APEX_ENCRYPTION_KEY_B64": base64.b64encode(b"short").decode()}, "exactly 32 bytes"),
        ({"APEX_SIMULATION_ENABLED": "true"}, "Simulated market data"),
        ({"APEX_CORS_ORIGINS": "*"}, "cannot be"),
        ({"APEX_LIVE_TRADING_ENABLED": "perhaps"}, "true or false"),
        ({"JARVIS_LIVE_TRADING_ENABLED": "true"}, "not used any more"),
        ({"APEX_LIVE_MAX_ORDER_VALUE": "0"}, "between 1 and 10,000,000"),
        ({"APEX_LIVE_MAX_DAY_VALUE": "99999999999"}, "between 1 and 10,000,000"),
        ({"APEX_LIVE_MAX_ORDER_VALUE": "5000", "APEX_LIVE_MAX_DAY_VALUE": "4000"}, "cannot be above"),
        ({"APEX_PORT": "eighty"}, "whole number"),
        ({"APEX_WORKER_ENABLED": "maybe"}, "true or false"),
        ({"APEX_TRUSTED_PROXIES": "the-proxy"}, "not an IP"),
        ({"APEX_ENV": "qa"}, "Unsupported APEX_ENV"),
    ],
)
def test_a_bad_configuration_stops_the_start(changes: dict[str, str], complaint: str) -> None:
    with pytest.raises(ConfigurationError, match=complaint):
        Settings.from_env(strict(**changes))


def test_development_keeps_its_own_keys_between_restarts(tmp_path: Path) -> None:
    environ = {"APEX_DATA_DIR": str(tmp_path)}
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
            APEX_ANTHROPIC_API_KEY="key-for-anthropic",
            APEX_DATABASE_URL="postgres://owner:password@db.internal/apex",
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


def test_settings_from_before_the_new_name_still_work(tmp_path: Path) -> None:
    old = {"JARVIS_PORT": "9100", "JARVIS_UPSTOX_PRIVATE_USE_ACK": "true", "PATH": "/bin"}
    assert current_names(old) == {"APEX_PORT": "9100", "APEX_UPSTOX_PRIVATE_USE_ACK": "true", "PATH": "/bin"}
    assert current_names({**old, "APEX_PORT": "9200"})["APEX_PORT"] == "9200", "the present name counts"
    assert current_names({**old, "APEX_PORT": ""})["APEX_PORT"] == "9100", "an empty one hides nothing"
    file = tmp_path / "settings"
    file.write_text('JARVIS_PORT=9300\nJARVIS_DATA_DIR="/old/data"\n', encoding="utf-8")
    seen = environment({"JARVIS_ENV_FILE": str(file)})
    assert (seen["APEX_PORT"], seen["APEX_DATA_DIR"]) == ("9300", "/old/data")
    # What the computer itself says wins over the file, whichever name each of them uses.
    file.write_text("APEX_PORT=9300\n", encoding="utf-8")
    assert environment({"JARVIS_PORT": "9400", "APEX_ENV_FILE": str(file)})["APEX_PORT"] == "9400"
    settings = Settings.from_env({"JARVIS_DATA_DIR": str(tmp_path), "JARVIS_PORT": "9500"})
    assert settings.port == 9500 and settings.data_dir == tmp_path
    # A switch from an old settings file never becomes a permission in the new version.
    with pytest.raises(ConfigurationError, match="not used any more"):
        Settings.from_env({"JARVIS_DATA_DIR": str(tmp_path), "JARVIS_LIVE_TRADING_ENABLED": "true"})


def test_a_database_from_before_the_new_name_is_used_further(tmp_path: Path) -> None:
    environ = {"APEX_DATA_DIR": str(tmp_path)}
    assert Settings.from_env(environ).database_url.endswith("/apex.db")
    (tmp_path / "jarvis.db").touch()
    assert Settings.from_env(environ).database_url.endswith("/jarvis.db")
    (tmp_path / "apex.db").touch()
    assert Settings.from_env(environ).database_url.endswith("/apex.db")
