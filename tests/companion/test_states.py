"""Which state the hologram shows, what it says, and how it keeps its settings."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from apps.companion.__main__ import address_of
from apps.companion.answers import from_council, from_jarvis
from apps.companion.moods import FRAMES, Mood, Situation, alarms, money, page_of, view, wait_before_asking_again
from apps.companion.store import Preferences, Store

WORK = {"id": "c1", "title": "Is the trend real?", "step": "Members answer", "done": 2, "of": 8, "asking": ["ultron"]}


def note(id_: str = "n1", severity: str = "alert", category: str = "order") -> dict[str, Any]:
    return {"id": id_, "severity": severity, "category": category, "title": f"Title {id_}", "message": "What to do."}


def ready(**changes: Any) -> Situation:
    return Situation(**({"connected": True, "has_key": True} | changes))


@pytest.mark.parametrize(
    ("now", "mood"),
    [
        (Situation(), Mood.UNCONNECTED),
        (Situation(code="ABCD-EFGH"), Mood.UNCONNECTED),
        (Situation(has_key=True), Mood.OFFLINE),
        (ready(), Mood.IDLE),
        (ready(quiet=True), Mood.ASLEEP),
        (ready(asking=True), Mood.THINKING),
        (ready(listening=True, asking=True), Mood.LISTENING),
        (ready(speaking=True), Mood.SPEAKING),
        (ready(state={"work": [WORK]}, asking=True), Mood.WORKING),
        (ready(state={"notifications": [note()], "work": [WORK]}), Mood.ALERT),
        (ready(state={"notifications": [note(severity="warning")]}), Mood.ALERT),
        (ready(state={"notifications": [note(severity="info")]}), Mood.IDLE),
        (ready(state={"notifications": [note(severity="warning")]}, quiet=True), Mood.ASLEEP),
        (ready(state={"notifications": [note()]}, quiet=True), Mood.ALERT),
        (ready(state={"notifications": [note()]}, seen={"n1"}), Mood.IDLE),
        (ready(state={"notifications": [note()]}, speaking=True), Mood.SPEAKING),
    ],
)
def test_one_state_is_chosen_for_every_situation(now: Situation, mood: Mood) -> None:
    assert view(now).mood is mood


def test_the_code_to_compare_is_the_headline() -> None:
    assert view(Situation(code="ABCD-EFGH")).title == "ABCD-EFGH"


def test_work_names_the_step_who_does_it_and_how_far_it_is() -> None:
    shown = view(ready(state={"work": [WORK]}))
    assert (shown.title, shown.detail, shown.progress, shown.identity) == (
        "Members answer (ULTRON)", "Is the trend real?", 0.25, "ultron",
    )  # fmt: skip


def test_an_alert_says_how_serious_it_is_and_what_to_do() -> None:
    serious = view(ready(state={"notifications": [note("a", "warning"), note("b", "alert")]}))
    assert (serious.title, serious.detail, serious.severity) == ("Title b", "What to do.", "critical")
    assert view(ready(state={"notifications": [note("a", "warning")]})).severity == "warning"
    assert [a["id"] for a in alarms(ready(state={"notifications": [note("a", "info"), note("b")]}))] == ["b"]


def test_every_kind_of_notification_leads_to_a_page() -> None:
    kinds = ("order", "broker", "paper_trading", "monitor", "monitor_failure:x", "else")
    assert [page_of(k) for k in kinds] == ["brokers", "brokers", "trade", "alerts", "alerts", "dashboard"]


def test_real_money_and_a_stop_are_said_plainly() -> None:
    assert money({}) == "Paper trading"
    assert money({"money": "live_trading"}) == "REAL MONEY orders allowed"
    assert money({"money": "practice", "stopped": True}) == "Practice account, emergency stop is on"


def test_it_asks_rarely_when_nothing_happens_and_ever_more_rarely_when_nobody_answers() -> None:
    assert wait_before_asking_again(ready(), 0, open_panel=False) == 5.0
    assert wait_before_asking_again(ready(), 0, open_panel=True) == 3.0
    assert wait_before_asking_again(ready(quiet=True), 0, open_panel=True) == 20.0
    assert wait_before_asking_again(ready(state={"work": [WORK]}), 0, open_panel=False) == 1.0
    waits = [wait_before_asking_again(ready(), n, open_panel=True) for n in range(1, 9)]
    assert waits == [2, 4, 8, 16, 30, 30, 30, 30]


def test_nothing_moves_while_it_rests() -> None:
    assert FRAMES[Mood.ASLEEP] == FRAMES[Mood.OFFLINE] == 0
    assert set(FRAMES) == set(Mood)
    assert max(FRAMES.values()) <= 24


def test_an_answer_of_jarvis_says_when_prices_are_simulated() -> None:
    plain = from_jarvis({"answer": "Up.", "session_id": "ask_1", "instrument": "TCS.NS", "data": {"real": True}})
    assert (plain.text, plain.note, plain.page, plain.instrument) == ("Up.", "", "assistant/ask_1", "TCS.NS")
    pretend = from_jarvis({"answer": "Up.", "data": {"real": False}, "proposal": {"side": "BUY"}})
    assert "simulated" in pretend.note
    assert "Nothing was ordered" in pretend.note
    assert from_jarvis({}).text == "There is no answer."


def test_a_members_answer_carries_the_result_of_each_check() -> None:
    found = {
        "id": "cnl_1", "state": "done", "instrument": "TCS.NS", "summary": {"text": "Mixed."},
        "members": [{"member": "ultron", "state": "answered", "detail": "", "model": "claude-opus-5-6"}],
        "claims": [
            {"member": "ultron", "text": "The trend is up.", "state": "holds"},
            {"member": "ultron", "text": "It rose 90%.", "state": "dropped"},
            {"member": "desk", "text": "Not mine.", "state": "holds"},
        ],
    }  # fmt: skip
    answer = from_council(found, "ultron")
    assert "The trend is up. (checked)" in answer.text
    assert "left out" in answer.text
    assert "Not mine" not in answer.text
    assert "Mixed." in answer.text
    assert "claude-opus-5-6" in answer.note
    assert answer.page == "council/cnl_1"


def test_a_member_that_could_not_answer_says_why() -> None:
    silent = {
        "id": "c",
        "state": "done",
        "members": [{"member": "ultron", "state": "unavailable", "detail": "No key."}],
    }
    assert from_council(silent, "ultron").text == "ULTRON did not answer. No key."
    assert from_council({"id": "c", "state": "done", "members": []}, "optimus").text.startswith("OPTIMUS PRIME did not")
    assert from_council({"id": "c", "state": "failed", "problem": "No prices."}, "ultron").text == "No prices."


def test_settings_survive_and_a_damaged_file_does_not_stop_it(tmp_path: Path) -> None:
    store = Store(tmp_path / "new")
    assert store.preferences() == Preferences()
    store.save(Preferences(quiet=True, identity="optimus", x=-40, y=12, avatars="C:/faces"))
    assert store.preferences() == Preferences(quiet=True, identity="optimus", x=-40, y=12, avatars="C:/faces")
    path = tmp_path / "new" / "companion.json"
    path.write_text(json.dumps({"quiet": "yes", "x": "left", "speak": False, "unknown": 1}), encoding="utf-8")
    assert store.preferences() == Preferences(speak=False)
    for broken in ("{", "[]", ""):
        path.write_text(broken, encoding="utf-8")
        assert store.preferences() == Preferences()


def test_the_key_is_kept_for_this_person_only(tmp_path: Path) -> None:
    store = Store(tmp_path)
    assert store.key() is None
    store.save_key("jrv_secret_key")
    assert store.key() == "jrv_secret_key"
    path = tmp_path / "companion.key"
    assert "jrv_secret_key" not in path.read_text(encoding="utf-8")
    if sys.platform == "win32":
        assert json.loads(path.read_text(encoding="utf-8"))["protected"] is True
    else:
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        # A key that Windows encrypted cannot be read elsewhere, and that is not an error.
        path.write_text(json.dumps({"protected": True, "key": "AAAA"}), encoding="utf-8")
        assert store.key() is None
    path.write_text("nonsense", encoding="utf-8")
    assert store.key() is None
    store.save_key(None)
    store.save_key(None)
    assert not path.exists()


def test_it_follows_the_port_of_the_application() -> None:
    assert address_of({}) == "http://127.0.0.1:8000"
    assert address_of({"APEX_PORT": " 8010 "}) == "http://127.0.0.1:8010"
