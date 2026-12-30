"""Puts the companion together: it looks at the application now and then, shows what it finds, and passes questions on.

It runs as a program of its own. When the browser or the application is closed it stays, and it connects again by
itself. It has no route to an order: see ``link``.
"""

from __future__ import annotations

import json
import os
import platform
import time
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QCoreApplication,
    QLockFile,
    QObject,
    QPoint,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QAction, QColor, QDesktopServices, QIcon, QPainter, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QSystemTrayIcon

from apps.companion import art, windows
from apps.companion.answers import Answer, from_council, from_jarvis
from apps.companion.link import Link, LinkError, NotConnectedError, OfflineError
from apps.companion.moods import NAMES, Situation, alarms, money, view, wait_before_asking_again
from apps.companion.speech import Voice, speakable
from apps.companion.store import Store
from apps.companion.window import Hologram

_PAIRING_LASTS = 600.0
_SPEECH_NOTE = (
    "Windows turns your speech into text with a service of Microsoft, and your voice goes there while its microphone "
    "sign is shown. This companion never hears or keeps it. It gets only the text.\n\n"
    "Press the microphone again to start."
)


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(object)


class _Task(QRunnable):
    """One question to the application, away from the drawing."""

    def __init__(self, work: Callable[[], Any]) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self.signals = _Signals()
        self._work = work

    def run(self) -> None:
        try:
            result = self._work()
        except LinkError as exc:
            self.signals.failed.emit(exc)
        except Exception as exc:
            # Whatever it is, the hologram goes on and says so.
            self.signals.failed.emit(LinkError(f"That did not work ({type(exc).__name__})."))
        else:
            self.signals.done.emit(result)


class Companion(QObject):
    """Everything that happens. The window only draws, and the link only talks."""

    changed = Signal()

    def __init__(self, store: Store, link: Link, root: Path, *, open_page: Callable[[str], Any] | None = None) -> None:
        super().__init__()
        self.store, self.link, self.root = store, link, root
        self.likes = store.preferences()
        self.now = Situation(has_key=link.has_key, quiet=self.likes.quiet, identity=self.likes.identity)
        if self.now.identity not in NAMES:
            self.now.identity = "jarvis"
        self.window = Hologram(on_top=self.likes.on_top)
        self.window.face.use_pictures(self.likes.avatars)
        self.voice = Voice(self)
        self.tray: QSystemTrayIcon | None = None
        self._open_page = open_page or (lambda address: QDesktopServices.openUrl(QUrl(address)))
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)
        self._tasks: set[_Task] = set()
        self._failures = 0
        self._told: set[str] | None = None
        self._pairing: dict[str, Any] | None = None
        self._instrument: str | None = None
        self._turn = 0
        self._closed = False
        self._again = self._timer(self.look)
        self._pause = self._timer(self._spoken)
        self._connect_again = self._timer(self._collect)
        w = self.window
        w.asked.connect(self.ask)
        w.chose.connect(self.choose)
        w.listen.connect(self.talk)
        w.opened.connect(self.open)
        w.quieted.connect(lambda: self.be_quiet(not self.now.quiet))
        w.read.connect(self.mark_read)
        w.acted.connect(self.connect_account)
        w.moved.connect(self._keep_place)
        w.resized.connect(self._sized)
        w.question.textChanged.connect(self._heard)
        self.voice.word.connect(w.face.pulse)
        self.voice.finished.connect(self._quieted)

    def _timer(self, run: Callable[[], None]) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(run)
        return timer

    def _do(self, work: Callable[[], Any], done: Callable[[Any], None], failed: Callable[[LinkError], None]) -> None:
        task = _Task(work)
        self._tasks.add(task)

        def finish(then: Callable[[Any], None]) -> Callable[[Any], None]:
            def end(value: Any) -> None:
                self._tasks.discard(task)
                if not self._closed:
                    then(value)

            return end

        task.signals.done.connect(finish(done))
        task.signals.failed.connect(finish(failed))
        self._pool.start(task)

    # Starting and ending --------------------------------------------------------------------------------------

    def start(self) -> None:
        self.window.place(self.likes.x, self.likes.y)
        self.window.show()
        self.show()
        self.look()

    def close(self) -> None:
        self._closed = True
        for timer in (self._again, self._pause, self._connect_again):
            timer.stop()
        self.voice.stop()
        self.window.hide()
        if self.tray:
            self.tray.hide()
        self._pool.waitForDone(3000)
        self.link.close()

    # Looking at the application -------------------------------------------------------------------------------

    def look(self) -> None:
        self._again.stop()
        self._do(self.link.state, self._seen, self._unseen)

    def _seen(self, state: dict[str, Any]) -> None:
        self.now.connected, self.now.has_key, self.now.state = True, True, state
        self._failures = 0
        self._announce(state.get("notifications", []))
        self.show()
        self._plan()

    def _unseen(self, why: LinkError) -> None:
        self._failures += 1
        if isinstance(why, NotConnectedError):
            self.now.has_key = False
        elif isinstance(why, OfflineError) or self._failures > 2:
            self.now.connected, self.now.state = False, {}
        self.show()
        self._plan()

    def _plan(self) -> None:
        wait = wait_before_asking_again(self.now, self._failures, open_panel=self.window.is_open)
        self._again.start(round(wait * 1000))

    def _announce(self, notes: list[dict[str, Any]]) -> None:
        """A message of Windows for what is new since the last look. Nothing is announced again after a restart."""
        ids = {n["id"] for n in notes}
        fresh = [] if self._told is None else [n for n in notes if n["id"] not in self._told]
        self._told = ids if self._told is None else self._told | ids
        wanted = [n for n in fresh if not self.now.quiet or n["severity"] == "alert"]
        if wanted and self.tray and not self.window.is_open:
            first = wanted[0]
            more = f"\nand {len(wanted) - 1} more" if len(wanted) > 1 else ""
            kind = QSystemTrayIcon.MessageIcon
            self.tray.showMessage(
                first["title"],
                first["message"] + more,
                kind.Information if first["severity"] == "info" else kind.Warning,
            )

    def show(self) -> None:
        now = self.now
        found = view(now)
        self.window.show_view(
            found, money=money(now.state) if now.connected else "", quiet=now.quiet, identity=now.identity
        )
        self.window.show_news(now.state.get("notifications", []) if now.has_key else [])
        self.window.call_to_act("Show the page again" if now.code else "Connect")
        if self.tray:
            self.tray.setToolTip(f"APEX-QUANTUM: {found.title}"[:120])
        self.changed.emit()

    # Connecting -----------------------------------------------------------------------------------------------

    def connect_account(self) -> None:
        if self._pairing and self.now.code:
            self._open_page(self.link.page_for(self._pairing))
            return
        self._do(lambda: self.link.ask_to_connect(platform.node() or "this computer"), self._opened, self._refused)

    def _opened(self, pairing: dict[str, Any]) -> None:
        self._pairing = {**pairing, "until": time.monotonic() + _PAIRING_LASTS}
        self.now.code = pairing["code"]
        self._open_page(self.link.page_for(pairing))
        self.show()
        self._connect_again.start(1500)

    def _collect(self) -> None:
        pairing = self._pairing
        if pairing is None:
            return
        if time.monotonic() > pairing["until"]:
            self._refused(LinkError("Ten minutes are over. Start again when you are ready."))
            return
        self._do(lambda: self.link.collect(pairing), self._collected, self._refused)

    def _collected(self, key: str | None) -> None:
        if key is None:
            self._connect_again.start(1500)
            return
        self.store.save_key(key)
        self._pairing, self.now.code, self.now.has_key = None, "", True
        self._failures = 0
        self.window.show_answer(
            "", "Connected. This companion can read and ask. It cannot place an order or change a limit."
        )
        self.look()

    def _refused(self, why: LinkError) -> None:
        self._pairing, self.now.code = None, ""
        self.show()
        self.window.show_answer("", str(why))

    def forget(self) -> None:
        """Remove the key from this computer. The settings page of the workstation can revoke it as well."""
        self.store.save_key(None)
        self.link.use_key(None)
        self.now = Situation(quiet=self.now.quiet, identity=self.now.identity)
        self.show()

    # Asking ---------------------------------------------------------------------------------------------------

    def choose(self, identity: str) -> None:
        self.now.identity, self.now.missing = identity, ""
        self.likes.identity = identity
        self.store.save(self.likes)
        self.show()
        if identity != "jarvis" and self.now.connected:
            self._do(self.link.seats, lambda seats: self._seat(identity, seats), lambda _: None)

    def _seat(self, identity: str, seats: dict[str, Any]) -> None:
        found = next((i for i in seats["identities"] if i["id"] == identity), None)
        if identity == self.now.identity and found and found["state"] != "ready":
            self.now.missing = f"{found['detail']} The council page of the workstation shows how to set it up"
            self.show()

    def ask(self, question: str) -> None:
        self.hush()
        self._pause.stop()
        self.now.listening, self.now.asking = False, True
        self._turn += 1
        turn, who, about = self._turn, self.now.identity, self._instrument
        self.window.show_answer(question, "")
        self.show()
        if who == "jarvis":
            self._do(
                lambda: self._to_jarvis(question, about),
                lambda a: self._answered(turn, question, a),
                lambda e: self._failed(turn, question, e),
            )
        else:
            self._do(
                lambda: self._to_member(question, who, about),
                lambda a: self._answered(turn, question, a),
                lambda e: self._failed(turn, question, e),
            )
            self._again.start(600)

    def _to_jarvis(self, question: str, about: str | None) -> Answer:
        found = self.link.ask(question)
        if found.get("status") == "needs_instrument" and about:
            # "And how risky is it?" goes on about the instrument of the last answer.
            found = self.link.ask(question, about)
        return from_jarvis(found)

    def _to_member(self, question: str, member: str, about: str | None) -> Answer:
        try:
            session = self.link.convene(question, member)
        except (OfflineError, NotConnectedError):
            raise
        except LinkError:
            if not about:
                raise
            session = self.link.convene(question, member, about)
        ends = time.monotonic() + 300
        while session["state"] == "running" and time.monotonic() < ends and not self._closed:
            time.sleep(1.0)
            session = self.link.session(session["id"])
        return from_council(session, member)

    def _answered(self, turn: int, question: str, answer: Answer) -> None:
        if turn != self._turn:
            return
        self.now.asking = False
        self._instrument = answer.instrument or self._instrument
        self.window.show_answer(question, answer.text, note=answer.note, page=answer.page)
        if self.likes.speak and not self.now.quiet and self.voice.say(speakable(answer.text)):
            self.now.speaking = True
        self.look()
        self.show()

    def _failed(self, turn: int, question: str, why: LinkError) -> None:
        if turn == self._turn:
            self.now.asking = False
            self.window.show_answer(question, str(why))
            self.look()
            self.show()

    # Speaking and listening -----------------------------------------------------------------------------------

    def talk(self) -> None:
        """The microphone button: interrupt, stop, or start Windows' own voice typing in the question field."""
        if self.now.speaking:
            self.hush()
            return
        if self.now.listening:
            self._end_listening()
            return
        if not windows.IS_WINDOWS:
            self.window.show_answer(
                "", "Speaking works on Windows, with its voice typing. Type your question here instead."
            )
            return
        if not self.likes.voice_agreed:
            self.likes.voice_agreed = True
            self.store.save(self.likes)
            self.window.show_answer("", _SPEECH_NOTE)
            return
        self.window.activateWindow()
        self.window.question.clear()
        self.window.question.setFocus()
        self.now.listening = True
        self.show()
        QTimer.singleShot(150, self._press)
        self._pause.start(20_000)

    def _press(self) -> None:
        if self.now.listening and not windows.toggle_voice_typing():
            self._end_listening()
            self.window.show_answer(
                "", "Windows did not open its voice typing. Press Windows and H yourself, then speak."
            )

    def _heard(self, text: str) -> None:
        # A pause of two seconds ends the question.
        if self.now.listening and text.strip():
            self._pause.start(2000)

    def _spoken(self) -> None:
        text = " ".join(self.window.question.text().split())
        self._end_listening()
        if text:
            self.window.question.clear()
            self.ask(text)

    def _end_listening(self) -> None:
        self._pause.stop()
        self.now.listening = False
        # Without a field to write into, Windows has nothing to listen for, and an answer read aloud is not typed in.
        self.window.question.clearFocus()
        self.show()

    def hush(self) -> None:
        self.voice.stop()

    def _quieted(self) -> None:
        self.now.speaking = False
        self.show()

    # What the person sets -------------------------------------------------------------------------------------

    def be_quiet(self, on: bool) -> None:
        self.now.quiet = self.likes.quiet = on
        if on:
            self.hush()
        self.store.save(self.likes)
        self.show()
        self._plan()

    def stay_on_top(self, on: bool) -> None:
        self.likes.on_top = on
        self.store.save(self.likes)
        self.window.keep_on_top(on)

    def read_aloud(self, on: bool) -> None:
        self.likes.speak = on
        if not on:
            self.hush()
        self.store.save(self.likes)

    def use_pictures(self, folder: str) -> None:
        self.likes.avatars = folder
        self.store.save(self.likes)
        self.window.face.use_pictures(folder)

    def open(self, page: str) -> None:
        self._open_page(f"{self.link.address}/#/{page}")

    def mark_read(self, ids: list[str]) -> None:
        self._do(lambda: self.link.mark_read(ids), lambda _: self.look(), lambda _: self.look())

    def _keep_place(self, at: QPoint) -> None:
        # The place of the orb is kept. The open panel moves aside at the edge of the screen and is not remembered.
        if not self.window.is_open:
            self.likes.x, self.likes.y = at.x(), at.y()
            self.store.save(self.likes)

    def _sized(self, is_open: bool) -> None:
        if not is_open:
            # What stood in the open panel was seen.
            self.now.seen |= {n["id"] for n in alarms(self.now)}
        self.show()
        self._plan()


# The menu, the icon near the clock, and one companion at a time -----------------------------------------------------


def icon() -> QIcon:
    picture = QPixmap(64, 64)
    picture.fill(Qt.GlobalColor.transparent)
    p = QPainter(picture)
    art.mark(p, QRectF(3, 3, 58, 58), "jarvis", QColor(art.TINTS["jarvis"]))
    p.end()
    return QIcon(picture)


def menu(companion: Companion, leave: Callable[[], None]) -> QMenu:
    made = QMenu()
    window = companion.window

    def add(text: str, run: Callable[..., Any], checked: Callable[[], bool] | None = None) -> QAction:
        action = QAction(text, made)
        if checked is not None:
            action.setCheckable(True)
            made.aboutToShow.connect(lambda: action.setChecked(checked()))
            action.setChecked(checked())
            action.triggered.connect(lambda on: run(on))
        else:
            action.triggered.connect(lambda: run())
        made.addAction(action)
        return action

    add("Show the hologram", lambda on: window.show() if on else window.hide(), window.isVisible)
    add("Open the workstation", lambda: companion.open(""))
    add("Open the AI council", lambda: companion.open("council"))
    made.addSeparator()
    add("Quiet: only serious alerts", companion.be_quiet, lambda: companion.now.quiet)
    add("Read answers aloud", companion.read_aloud, lambda: companion.likes.speak).setEnabled(companion.voice.available)
    add("Always on top", companion.stay_on_top, lambda: companion.likes.on_top)
    start = add(
        "Start with Windows", lambda on: windows.start_with_windows(on, companion.root), windows.starts_with_windows
    )
    start.setVisible(windows.IS_WINDOWS)

    def pictures() -> None:
        folder = QFileDialog.getExistingDirectory(
            None, "A folder with jarvis.png, ultron.png, optimus.png, bumblebee.png"
        )
        if folder:
            companion.use_pictures(folder)

    add("Use my own pictures…", pictures)
    add("Use the built-in faces", lambda: companion.use_pictures(""))
    made.addSeparator()
    add("Disconnect from my account", companion.forget)
    add("Close the companion", leave)
    return made


class OnlyOne(QObject):
    """One companion for each person. A second start only talks to the first one."""

    called = Signal()
    ended = Signal()

    def __init__(self, folder: Path) -> None:
        super().__init__()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = QLockFile(str(folder / "companion.lock"))
        self._lock.setStaleLockTime(0)
        self._name = f"apex-companion-{zlib.crc32(str(folder).encode('utf-8'))}"
        self._server: QLocalServer | None = None

    def first(self) -> bool:
        if not self._lock.tryLock(100):
            return False
        QLocalServer.removeServer(self._name)
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._knock)
        self._server.listen(self._name)
        return True

    def tell(self, word: bytes) -> None:
        """Say ``show`` or ``end`` to the companion that is already there."""
        socket = QLocalSocket()
        socket.connectToServer(self._name)
        if not socket.waitForConnected(1000):
            return
        socket.write(word)
        socket.waitForBytesWritten(1000)
        # The listener hangs up once it has read the word. Hanging up first can lose the word on Windows.
        ends = time.monotonic() + 3
        while socket.state() is QLocalSocket.LocalSocketState.ConnectedState and time.monotonic() < ends:
            QCoreApplication.processEvents()
            time.sleep(0.005)

    def gone(self, wait_ms: int = 8000) -> bool:
        """Whether the other companion has ended."""
        return self._lock.tryLock(wait_ms)

    def _knock(self) -> None:
        socket = self._server.nextPendingConnection() if self._server else None
        if socket is None:
            return
        if not socket.bytesAvailable():
            socket.waitForReadyRead(1000)
        word = bytes(socket.readAll().data())
        socket.disconnectFromServer()
        socket.deleteLater()
        signal = {b"show": self.called, b"end": self.ended}.get(word)
        if signal is not None:
            signal.emit()


def stop(folder: Path) -> int:
    """End the companion that is running."""
    application = QCoreApplication.instance() or QCoreApplication([])
    only = OnlyOne(folder)
    if only.first():
        print("The companion is not running.")
        return 0
    only.tell(b"end")
    ended = only.gone()
    print("The companion has ended." if ended else "The companion did not answer. End it from its menu.")
    del application
    return 0 if ended else 1


def run(store: Store, link: Link, root: Path, *, measure: float = 0.0) -> int:
    application = QApplication.instance() or QApplication([])
    assert isinstance(application, QApplication)  # noqa: S101  # nosec B101
    application.setApplicationName("APEX-QUANTUM companion")
    application.setQuitOnLastWindowClosed(False)
    only = OnlyOne(store.folder)
    if not only.first():
        only.tell(b"show")
        print("The companion is already running.")
        return 0
    windows.yield_to_other_programs()
    companion = Companion(store, link, root)
    choices = menu(companion, application.quit)
    companion.window.menu_wanted.connect(choices.popup)
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = QSystemTrayIcon(icon(), companion)
        tray.setContextMenu(choices)
        tray.activated.connect(lambda why: _clicked(companion, why))
        tray.messageClicked.connect(lambda: _bring(companion))
        tray.show()
        companion.tray = tray
    only.called.connect(lambda: _bring(companion))
    only.ended.connect(application.quit)
    application.aboutToQuit.connect(companion.close)
    companion.start()
    if measure:
        _measure(application, companion, measure)
    return application.exec()


def _clicked(companion: Companion, why: QSystemTrayIcon.ActivationReason) -> None:
    if why == QSystemTrayIcon.ActivationReason.Trigger:
        companion.window.hide() if companion.window.isVisible() else _bring(companion)


def _bring(companion: Companion) -> None:
    companion.window.show()
    companion.window.raise_()
    if not companion.window.is_open:
        companion.window.toggle()


def _measure(application: QApplication, companion: Companion, seconds: float) -> None:
    """Print what the companion costs while it only waits, then end."""

    def begin() -> None:
        cpu, clock, drawn = time.process_time(), time.monotonic(), companion.window.face.drawn

        def end() -> None:
            passed = time.monotonic() - clock
            print(json.dumps({
                "seconds": round(passed, 1), "state": str(companion.window.face.view.mood),
                "cpu_percent_of_one_core": round(100 * (time.process_time() - cpu) / passed, 2),
                "cores": os.cpu_count(), "memory_mb": windows.memory_mb(),
                "pictures_per_second": round((companion.window.face.drawn - drawn) / passed, 1),
            }), flush=True)  # fmt: skip
            application.quit()

        QTimer.singleShot(round(seconds * 1000), end)

    QTimer.singleShot(3000, begin)  # The first moments load fonts and pictures, which happens once.
