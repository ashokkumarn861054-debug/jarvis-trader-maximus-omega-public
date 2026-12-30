"""The window itself, drawn without a screen."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent
from PySide6.QtWidgets import QApplication

from apps.companion import app as program
from apps.companion import windows
from apps.companion.app import Companion, OnlyOne, menu
from apps.companion.link import LinkError, NotConnectedError, OfflineError
from apps.companion.moods import NAMES, Mood, View
from apps.companion.speech import Voice, speakable
from apps.companion.store import Store
from apps.companion.window import ORB, PANEL, Hologram

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def screen() -> QApplication:
    found = QApplication.instance() or QApplication([])
    assert isinstance(found, QApplication)
    return found


def until(screen: QApplication, true: Callable[[], bool], seconds: float = 8.0) -> None:
    ends = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < ends, "it did not happen in time"
        screen.processEvents()
        time.sleep(0.005)


class PretendLink:
    """Answers like the application, from this process."""

    address = "http://127.0.0.1:8000"

    def __init__(self, key: str | None = "jrv_x") -> None:
        self.key = key
        self.report: dict[str, Any] = {"money": "paper", "notifications": [], "work": []}
        self.fault: LinkError | None = None
        self.asked: list[tuple[str, ...]] = []
        self.allowed: str | None = None
        self.read: list[str] = []
        self.jarvis: dict[str, Any] = {"answer": "It leans up.", "session_id": "ask_1", "instrument": "TCS.NS"}

    has_key = property(lambda self: bool(self.key))

    def use_key(self, key: str | None) -> None:
        self.key = key

    def close(self) -> None: ...

    def state(self) -> dict[str, Any]:
        if self.fault:
            raise self.fault
        if not self.key:
            raise NotConnectedError("The companion is not connected yet.")
        return self.report

    def ask_to_connect(self, device: str) -> dict[str, Any]:
        return {"id": "p1", "secret": "s", "code": "KTRW-7HMQ"}

    def page_for(self, pairing: dict[str, Any]) -> str:
        return f"{self.address}/#/companion/{pairing['id']}"

    def collect(self, pairing: dict[str, Any]) -> str | None:
        if self.allowed == "no":
            raise LinkError("You did not allow the connection.")
        self.key = self.allowed or self.key
        return self.allowed

    def seats(self) -> dict[str, Any]:
        return {"identities": [{"id": "ultron", "state": "no_key", "detail": "It has no key."}]}

    def ask(self, question: str, instrument: str | None = None) -> dict[str, Any]:
        self.asked.append(("jarvis", question, instrument or ""))
        if question == "And how risky is it?" and not instrument:
            return {"status": "needs_instrument", "answer": "Which one?"}
        return self.jarvis

    def convene(self, question: str, member: str, instrument: str | None = None) -> dict[str, Any]:
        self.asked.append((member, question, instrument or ""))
        return {"id": "cnl_1", "state": "running", "instrument": "TCS.NS"}

    def session(self, session_id: str) -> dict[str, Any]:
        return {
            "id": session_id, "state": "done", "instrument": "TCS.NS",
            "claims": [{"member": "ultron", "text": "It holds.", "state": "holds"}],
            "members": [{"member": "ultron", "state": "answered", "detail": "", "model": "m"}],
        }  # fmt: skip

    def mark_read(self, ids: list[str]) -> None:
        self.read += ids
        self.report["notifications"] = []


@pytest.fixture
def link() -> PretendLink:
    return PretendLink()


@pytest.fixture
def companion(screen: QApplication, link: PretendLink, tmp_path: Path) -> Iterator[Companion]:
    opened: list[str] = []
    made = Companion(Store(tmp_path), link, tmp_path, open_page=opened.append)  # type: ignore[arg-type]
    made.opened = opened  # type: ignore[attr-defined]
    made.start()
    yield made
    made.close()


def mood(companion: Companion) -> Mood:
    return companion.window.face.view.mood


def picture(window: Hologram) -> QImage:
    drawn = QImage(window.size(), QImage.Format.Format_ARGB32_Premultiplied)
    drawn.fill(Qt.GlobalColor.transparent)
    window.render(drawn)
    return drawn


def test_every_state_and_face_is_drawn_and_looks_different(screen: QApplication) -> None:
    window = Hologram()
    window.show()
    seen = set()
    for is_open in (False, True):
        if is_open:
            window.toggle()
        for identity in NAMES:
            for state in Mood:
                window.show_view(
                    View(state, "Title", "Detail", identity=identity, severity="critical"), identity=identity
                )
                window.face._born = time.monotonic() - 2.0
                drawn = picture(window)
                assert drawn.pixelColor(window.width() // 2, 70).alpha() > 0
                seen.add(bytes(drawn.constBits()))  # type: ignore[arg-type]
    # Offline and unconnected look the same for all four in the small form, and nearly all others differ.
    assert len(seen) > 50
    window.hide()


def test_the_background_around_the_orb_is_clear(screen: QApplication) -> None:
    window = Hologram()
    window.show()
    window.show_view(View(Mood.IDLE, "JARVIS"))
    drawn = picture(window)
    assert drawn.pixelColor(2, 2).alpha() == 0
    assert drawn.pixelColor(window.width() - 3, 80).alpha() == 0
    window.hide()


def test_it_opens_into_a_panel_and_becomes_small_again(companion: Companion, screen: QApplication) -> None:
    window = companion.window
    until(screen, lambda: mood(companion) is Mood.IDLE)
    before = window.mapToGlobal(window.face.geometry().center())
    window.toggle()
    assert window.size() == PANEL
    room = window.screen().availableGeometry()
    assert room.contains(window.geometry())
    window.toggle()
    assert window.size().height() == ORB + 30
    # At the edge of the screen the panel moved aside, and the orb is still inside.
    assert room.contains(window.geometry())
    assert (window.mapToGlobal(window.face.geometry().center()) - before).manhattanLength() < 700


def test_a_click_opens_it_and_a_drag_moves_it(companion: Companion) -> None:
    face, window = companion.window.face, companion.window

    def mouse(kind: QEvent.Type, at: QPoint) -> None:
        held = Qt.MouseButton.LeftButton
        event = QMouseEvent(kind, QPointF(at), QPointF(window.pos() + at), held, held, Qt.KeyboardModifier.NoModifier)
        {QEvent.Type.MouseButtonPress: face.mousePressEvent, QEvent.Type.MouseMove: face.mouseMoveEvent,
         QEvent.Type.MouseButtonRelease: face.mouseReleaseEvent}[kind](event)  # fmt: skip

    window.move(200, 200)
    start = window.pos()
    mouse(QEvent.Type.MouseButtonPress, QPoint(60, 60))
    mouse(QEvent.Type.MouseMove, QPoint(100, 90))
    mouse(QEvent.Type.MouseButtonRelease, QPoint(60, 60))
    assert window.pos() - start == QPoint(40, 30)
    assert not window.is_open
    assert (companion.likes.x, companion.likes.y) == (240, 230)
    assert companion.store.preferences().x == 240
    mouse(QEvent.Type.MouseButtonPress, QPoint(60, 60))
    mouse(QEvent.Type.MouseButtonRelease, QPoint(60, 60))
    assert window.is_open


def test_it_draws_only_while_something_moves(companion: Companion, screen: QApplication) -> None:
    face = companion.window.face
    until(screen, lambda: mood(companion) is Mood.IDLE)
    assert face._timer.isActive()
    companion.be_quiet(True)
    assert not face._timer.isActive()
    screen.processEvents()
    drawn = face.drawn
    ends = time.monotonic() + 0.4
    while time.monotonic() < ends:
        screen.processEvents()
    assert face.drawn == drawn
    companion.be_quiet(False)
    assert face._timer.isActive()
    companion.window.hide()
    assert not face._timer.isActive()


def test_it_connects_after_the_person_allowed_it(screen: QApplication, tmp_path: Path) -> None:
    link, opened = PretendLink(key=None), []
    made = Companion(Store(tmp_path), link, tmp_path, open_page=opened.append)  # type: ignore[arg-type]
    made.start()
    assert mood(made) is Mood.UNCONNECTED
    made.window.acted.emit()
    until(screen, lambda: made.now.code == "KTRW-7HMQ")
    assert opened == ["http://127.0.0.1:8000/#/companion/p1"]
    made.window.acted.emit()  # The page can be shown again.
    assert len(opened) == 2
    link.allowed = "jrv_new"
    until(screen, lambda: mood(made) is Mood.IDLE)
    assert made.store.key() == "jrv_new"
    made.forget()
    assert (made.store.key(), link.key, mood(made)) == (None, None, Mood.UNCONNECTED)
    made.close()


def test_a_refusal_is_said_and_leaves_no_key(screen: QApplication, tmp_path: Path) -> None:
    link = PretendLink(key=None)
    link.allowed = "no"
    made = Companion(Store(tmp_path), link, tmp_path, open_page=lambda _: None)  # type: ignore[arg-type]
    made.start()
    made.window.acted.emit()
    until(screen, lambda: "did not allow" in made.window._answer.toPlainText())
    assert (made.now.code, made.store.key()) == ("", None)
    made.close()


def test_it_waits_for_the_application_and_comes_back_by_itself(
    companion: Companion, link: PretendLink, screen: QApplication
) -> None:
    until(screen, lambda: mood(companion) is Mood.IDLE)
    link.fault = OfflineError("APEX-QUANTUM is not running on this computer.")
    companion.look()
    until(screen, lambda: mood(companion) is Mood.OFFLINE)
    assert 1500 < companion._again.interval() <= 2500
    link.fault = None
    until(screen, lambda: mood(companion) is Mood.IDLE)
    link.fault = NotConnectedError("The companion's key is no longer valid.")
    companion.look()
    until(screen, lambda: mood(companion) is Mood.UNCONNECTED)


def test_a_question_goes_to_the_chosen_identity(companion: Companion, link: PretendLink, screen: QApplication) -> None:
    window = companion.window
    until(screen, lambda: mood(companion) is Mood.IDLE)
    window.toggle()
    window.question.setText("  What is the   trend of TCS? ")
    window.question.returnPressed.emit()
    assert mood(companion) is Mood.THINKING
    until(screen, lambda: "It leans up." in window._answer.toPlainText())
    companion.ask("And how risky is it?")
    until(screen, lambda: len(link.asked) == 3 and not companion.now.asking)
    assert link.asked == [
        ("jarvis", "What is the trend of TCS?", ""),
        ("jarvis", "And how risky is it?", ""),
        ("jarvis", "And how risky is it?", "TCS.NS"),
    ]
    companion.choose("ultron")
    until(screen, lambda: "no key" in companion.now.missing)
    companion.ask("Is it real?")
    until(screen, lambda: "It holds. (checked)" in window._answer.toPlainText())
    assert link.asked[-1] == ("ultron", "Is it real?", "")
    assert companion.store.preferences().identity == "ultron"
    window._page_buttons[0].click()
    assert companion.opened[-1].endswith("/#/council/cnl_1")  # type: ignore[attr-defined]


def test_an_answer_is_only_text(companion: Companion, link: PretendLink, screen: QApplication) -> None:
    """A page or a model could put markup into an answer. It must not become a link, a picture, or a request."""
    link.jarvis = {"answer": '<img src="http://evil.example/x.png"><a href="http://evil.example">click</a>'}
    companion.window.toggle()
    companion.ask("Anything?")
    until(screen, lambda: "evil.example" in companion.window._answer.toPlainText())
    assert '<img src="http://evil.example/x.png">' in companion.window._answer.toPlainText()
    inside = companion.window._answer.document().toHtml()
    assert "<img" not in inside
    assert "<a " not in inside


def test_alerts_wake_it_and_are_calm_after_they_were_seen(
    companion: Companion, link: PretendLink, screen: QApplication
) -> None:
    until(screen, lambda: mood(companion) is Mood.IDLE)
    link.report["notifications"] = [
        {
            "id": "n1",
            "severity": "alert",
            "category": "broker",
            "title": "The records do not agree",
            "message": "Look at the Brokers page.",
        }
    ]
    companion.look()
    until(screen, lambda: mood(companion) is Mood.ALERT)
    companion.window.toggle()
    assert mood(companion) is Mood.ALERT
    companion.window.toggle()
    assert mood(companion) is Mood.IDLE
    companion.window.read.emit(["n1"])
    until(screen, lambda: link.read == ["n1"] and not companion.now.state["notifications"])


def test_the_menu_sets_what_the_person_wants(
    companion: Companion, screen: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    left: list[bool] = []
    choices = menu(companion, lambda: left.append(True))
    actions = {a.text(): a for a in choices.actions() if a.text()}
    actions["Quiet: only serious alerts"].trigger()
    assert companion.store.preferences().quiet is True
    actions["Always on top"].trigger()
    assert companion.store.preferences().on_top is False
    assert not companion.window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    actions["Open the AI council"].trigger()
    assert companion.opened == ["http://127.0.0.1:8000/#/council"]  # type: ignore[attr-defined]
    actions["Close the companion"].trigger()
    assert left == [True]


def test_own_pictures_take_the_place_of_the_faces(companion: Companion, tmp_path: Path, screen: QApplication) -> None:
    own = QImage(64, 64, QImage.Format.Format_RGB32)
    own.fill(QColor("#00ff00"))
    own.save(str(tmp_path / "jarvis.png"))
    (tmp_path / "ultron.png").write_bytes(b"not a picture")
    until(screen, lambda: mood(companion) is Mood.IDLE)
    companion.use_pictures(str(tmp_path))
    assert picture(companion.window).pixelColor(44 + ORB // 2, ORB // 2) == QColor("#00ff00")
    assert set(companion.window.face._pictures) == {"jarvis"}
    companion.use_pictures("")
    assert picture(companion.window).pixelColor(44 + ORB // 2, ORB // 2) != QColor("#00ff00")


def test_the_microphone_says_where_the_voice_goes_first(
    companion: Companion, monkeypatch: pytest.MonkeyPatch, screen: QApplication
) -> None:
    pressed: list[bool] = []
    monkeypatch.setattr(program.windows, "IS_WINDOWS", True)
    monkeypatch.setattr(program.windows, "toggle_voice_typing", lambda: pressed.append(True) or True)
    until(screen, lambda: mood(companion) is Mood.IDLE)
    companion.window.toggle()
    companion.talk()
    assert "Microsoft" in companion.window._answer.toPlainText()
    assert mood(companion) is Mood.IDLE
    companion.talk()
    assert mood(companion) is Mood.LISTENING
    until(screen, lambda: bool(pressed))
    companion.window.question.setText("What is the trend of TCS?")
    assert companion._pause.interval() == 2000
    companion._spoken()
    assert mood(companion) is Mood.THINKING
    assert companion.window.question.text() == ""
    until(screen, lambda: "It leans up." in companion.window._answer.toPlainText())
    # What Windows writes after that stays in the field and is not sent.
    asked = len(companion.link.asked)  # type: ignore[attr-defined]
    companion.window.question.setText("it leans up")
    assert companion.now.listening is False
    assert not companion._pause.isActive()
    assert len(companion.link.asked) == asked  # type: ignore[attr-defined]


def test_without_windows_the_microphone_button_says_so(companion: Companion, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(program.windows, "IS_WINDOWS", False)
    companion.talk()
    assert "works on Windows" in companion.window._answer.toPlainText()


def test_a_second_start_calls_the_first(screen: QApplication, tmp_path: Path) -> None:
    first, heard = OnlyOne(tmp_path), []
    first.called.connect(lambda: heard.append("show"))
    first.ended.connect(lambda: heard.append("end"))
    assert first.first() is True
    second = OnlyOne(tmp_path)
    assert second.first() is False
    second.tell(b"show")
    until(screen, lambda: heard == ["show"])
    second.tell(b"end")
    until(screen, lambda: heard == ["show", "end"])


def test_it_can_be_ended_from_the_command_line(tmp_path: Path) -> None:
    home = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"}
    call = [sys.executable, "-m", "apps.companion"]

    def ends(*more: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([*call, *more], env=home, cwd=ROOT, capture_output=True, text=True, timeout=60)  # noqa: S603

    assert "not running" in ends("--stop").stdout
    running = subprocess.Popen(call, env=home, cwd=ROOT)  # noqa: S603
    try:
        end = time.monotonic() + 30
        while not list(tmp_path.glob(".*/companion.lock")):
            assert time.monotonic() < end and running.poll() is None
            time.sleep(0.05)
        assert "already running" in ends().stdout
        assert "has ended" in ends("--stop").stdout
        assert running.wait(20) == 0
    finally:
        running.kill()


def test_an_answer_is_read_out_without_signs() -> None:
    assert (
        speakable("- RELIANCE.NS rose 2.5%.\n- It costs ₹1,512.") == "RELIANCE rose 2.5 percent. It costs rupees 1,512."
    )
    assert speakable("One. Two. Three. Four. Five. Six.").endswith("Five. The rest is on the screen.")


@pytest.mark.skipif(sys.platform != "win32", reason="the voices are a part of Windows")
def test_windows_reads_a_sentence_and_tells_each_word(screen: QApplication, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APEX_COMPANION_SILENT", "1")
    voice, words, ends = Voice(), [], []
    voice.word.connect(lambda: words.append(1))
    voice.finished.connect(lambda: ends.append(1))
    assert voice.say("Reliance leans up. $(exit) `whoami` ; Write-Host x")
    until(screen, lambda: bool(ends), 60)
    assert len(words) >= 3
    assert voice.say("This is stopped at once, before it has finished the sentence.")
    voice.stop()
    assert not voice.speaking


@pytest.mark.skipif(sys.platform != "win32", reason="this is about the sign-in of Windows")
def test_starting_with_windows_is_turned_on_and_off(tmp_path: Path) -> None:
    before = windows.starts_with_windows()
    try:
        windows.start_with_windows(True, tmp_path)
        assert windows.starts_with_windows()
        assert "start.py" in windows.start_command(tmp_path)
        windows.start_with_windows(False, tmp_path)
        assert not windows.starts_with_windows()
        windows.start_with_windows(False, tmp_path)
    finally:
        if before:
            windows.start_with_windows(True, tmp_path)


def test_it_knows_its_own_size() -> None:
    size = windows.memory_mb()
    assert size is not None
    assert 10 < size < 2000
