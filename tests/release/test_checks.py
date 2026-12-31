"""The commands that produce the evidence must not call something proven that was not."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.configuration.settings import Settings
from scripts import check_sources
from scripts.verify import Counts
from services.market_data.providers.base import ProviderError
from tests.support.market import Clock, ScriptedProvider

RESULTS = """<testsuites><testsuite tests="5" failures="1" errors="1" skipped="1">
<testcase classname="tests.quant.test_tails" name="a" time="0.1"/>
<testcase classname="tests.api.test_system" name="b" time="0.1"/>
<testcase classname="tests.api.test_system" name="c" time="0.1"><failure message="no">no</failure></testcase>
<testcase classname="tests.risk.test_limits" name="d" time="0.1"><error message="no">no</error></testcase>
<testcase classname="tests.companion.test_hologram" name="e" time="0"><skipped message="needs Windows"/></testcase>
</testsuite></testsuites>"""


def test_only_tests_that_passed_count_for_a_level(tmp_path: Path) -> None:
    report = tmp_path / "part1.xml"
    report.write_text(RESULTS, encoding="utf-8")
    counts = Counts()
    counts.add(report)
    counts.add(report)
    assert (counts.selected, counts.failed, counts.skipped) == (10, 4, 2)
    assert dict(counts.levels) == {"L0": 2, "L1": 2}
    assert counts.left_out == ["tests.companion.test_hologram::e: needs Windows"] * 2


def _source(name: str, clock: Clock, price: float) -> ScriptedProvider:
    source = ScriptedProvider(clock, provider_id=name)
    source.title = name.title()
    for symbol in check_sources.SYMBOLS[name]:
        source.prices[symbol] = (price - 0.05, price + 0.05)
        source.set_closes(symbol, "1d", [price * (1 + 0.001 * (i % 5)) for i in range(check_sources.BARS + 5)])
    return source


def test_the_check_of_the_sources_tells_answers_failures_and_missing_keys_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock(datetime.now(UTC) - timedelta(seconds=1))
    good, wrong, broken, absent = (
        _source("kraken", clock, 100.0), _source("coinbase", clock, 104.0), _source("ecb", clock, 1.1),
        _source("alpha_vantage", clock, 50.0),
    )  # fmt: skip
    broken.failure = ProviderError("The source answered with status 503.")
    absent.is_configured = False
    monkeypatch.setattr(check_sources, "build_providers", lambda settings: [good, wrong, broken, absent])
    rows = check_sources.check(Settings.from_env({"APEX_NEWS_SOURCES": "false"}), tmp_path)

    found = {(r.kind, r.source): r for r in rows}
    assert found["prices", "Kraken"].state == "answered" and "daily bars up to" in found["prices", "Kraken"].found
    assert found["prices", "Ecb"].state == "FAILED" and "503" in found["prices", "Ecb"].found
    assert found["prices", "Alpha_Vantage"].state == "not set up" and not absent.calls
    # Two exchanges that disagree by 4% mean that one is read wrongly, although both answered.
    assert found["agreement", "BTCUSD on Kraken and Coinbase"].state == "FAILED"
    assert found["news", "all publishers"].state == "not set up"


def test_its_exit_code_fails_when_a_source_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ok = check_sources.Row("prices", "Kraken", check_sources.ANSWERED, "BTCUSD: 100", 12)
    bad = check_sources.Row("prices", "Binance", check_sources.FAILED, "It did not answer.", 9)
    monkeypatch.setenv("APEX_DATA_DIR", str(tmp_path))
    for rows, code in (([ok], 0), ([ok, bad], 1)):
        monkeypatch.setattr(check_sources, "check", lambda settings, folder, rows=rows: rows)
        assert check_sources.main(["--json", str(tmp_path / "out.json")]) == code
    assert "1 answered, 1 failed, 0 not set up." in capsys.readouterr().out
    assert '"level": "L3 live, reading only"' in (tmp_path / "out.json").read_text(encoding="utf-8")
