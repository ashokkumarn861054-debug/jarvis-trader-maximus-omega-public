"""The hologram on the desktop: a small orb above your windows that opens into a panel.

It has no title bar and a transparent background. What it shows is decided in ``moods``, and how it looks in ``art``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QContextMenuEvent,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QHideEvent,
    QIcon,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPixmap,
    QShowEvent,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from apps.companion import art
from apps.companion.moods import FRAMES, NAMES, ROLES, Mood, View, page_of

ORB = 132
CAPTION = 30
PANEL = QSize(400, 610)
INK, SOFT, FAINT = "#e6f1fb", "#a9bdd3", "#8296ad"
_STYLE = f"""
QLabel, QTextBrowser, QLineEdit, QToolButton {{ background: transparent; border: 0; color: {INK}; font-size: 13px; }}
QLabel#soft {{ color: {SOFT}; font-size: 12px; }}
QLabel#micro {{ color: {FAINT}; font-size: 11px; font-weight: 600; letter-spacing: 1px; }}
QScrollArea, QWidget#inside {{ background: transparent; border: 0; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
QScrollBar::handle:vertical {{ background: rgba(140, 190, 230, 90); border-radius: 4px; min-height: 28px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; background: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QLineEdit {{ background: rgba(6, 16, 32, 210); border: 1px solid rgba(120, 180, 225, 110); border-radius: 4px;
  padding: 9px 11px; selection-background-color: #1f6f97; }}
QLineEdit:focus {{ border: 1px solid #58d0ff; }}
QToolButton {{ border: 1px solid rgba(120, 180, 225, 70); border-radius: 4px; padding: 7px 10px; color: {INK}; }}
QToolButton:hover, QToolButton:focus {{ border: 1px solid #58d0ff; background: rgba(88, 208, 255, 34); }}
QToolButton:pressed {{ background: rgba(88, 208, 255, 70); }}
QToolButton:disabled {{ color: {FAINT}; border-color: rgba(120, 180, 225, 35); }}
QToolButton#bare {{ border-color: transparent; padding: 4px 7px; }}
QToolButton#idea {{ border-color: rgba(120, 180, 225, 45); color: {SOFT}; text-align: left; padding: 8px 12px; }}
QToolButton#idea:hover, QToolButton#idea:focus {{ color: {INK}; border-color: #58d0ff; }}
QToolButton#main {{ background: #1c86b5; border-color: #58d0ff; font-weight: 600; }}
QToolTip {{ background: #0b1628; color: {INK}; border: 1px solid #2c4a68; padding: 4px; }}
"""
#: A few questions to start with, suited to who is asked.
IDEAS = {
    "jarvis": ("What is the trend of Reliance?", "How far could Bitcoin move in a week?", "How risky is my account?"),
    "ultron": ("What speaks against buying TCS now?", "Is the trend of Reliance real?", "Check the case for Bitcoin"),
    "optimus": ("Describe the chart of Nifty 50", "Where does Reliance often turn?", "How has Infosys moved?"),
    "bumblebee": ("What was reported about Infosys?", "What moved Bitcoin this week?", "When does TCS report results?"),
}


def _sentence(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - 1].rstrip() + "…"


class Face(QWidget):
    """The moving picture. It draws only as often as the state needs, and not at all while nothing moves."""

    clicked = Signal()
    dragged = Signal(QPoint)
    dropped = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._view = View(Mood.UNCONNECTED, "")
        self._born = time.monotonic()
        self._level = 0.0
        self._quiet = False
        self._pictures: dict[str, QPixmap] = {}
        self._grip: QPoint | None = None
        self._moved = False
        #: Whether the full face is drawn, or only the orb.
        self.portrait = False
        #: How often it was drawn. The tests and the measurement read it.
        self.drawn = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("APEX-QUANTUM companion")

    @property
    def view(self) -> View:
        return self._view

    def show_view(self, view: View) -> None:
        self._view = view
        self._pace()
        self.update()

    def use_pictures(self, folder: str) -> None:
        """A person's own pictures instead of the faces, named after the identities."""
        self._pictures.clear()
        for name in NAMES:
            path = Path(folder) / f"{name}.png" if folder else None
            if (
                path
                and path.is_file()
                and path.stat().st_size <= 8_000_000
                and not (found := QPixmap(str(path))).isNull()
            ):
                self._pictures[name] = found
        self.update()

    def rest(self, on: bool) -> None:
        """No movement at all, for example while the panel is hidden or the person asked for calm."""
        self._quiet = on
        self._pace()

    def pulse(self) -> None:
        """A word was spoken."""
        self._level = 1.0

    @property
    def frames(self) -> int:
        return 0 if self._quiet or not self.isVisible() else FRAMES[self._view.mood]

    def _pace(self) -> None:
        if self.frames:
            wait = round(1000 / self.frames)
            if not self._timer.isActive() or self._timer.interval() != wait:
                self._timer.start(wait)
        else:
            self._timer.stop()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._pace()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self._timer.stop()

    def _tick(self) -> None:
        self._level *= 0.86
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        self.drawn += 1
        p = QPainter(self)
        box, t = QRectF(self.rect()), time.monotonic() - self._born
        level = self._level if self._view.mood is Mood.SPEAKING else 0.0
        own = self._pictures.get(self._view.identity)
        if own is not None and self._view.mood not in (Mood.OFFLINE, Mood.UNCONNECTED):
            self._own(p, box, own, t, level)
        elif self.portrait:
            art.face(p, box, self._view, t, level)
        else:
            art.orb(p, min(box.width(), box.height()), self._view, t, level)
        p.end()

    def _own(self, p: QPainter, box: QRectF, picture: QPixmap, t: float, level: float) -> None:
        """The person's picture in a circle, with the ring of the state around it."""
        side = min(box.width(), box.height())
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        art.ring(p, side, self._view, t, level)
        r = side * 0.3
        round_ = QPainterPath()
        round_.addEllipse(QPointF(side / 2, side / 2), r, r)
        p.setClipPath(round_)
        scale = 2 * r / min(picture.width(), picture.height())
        w, h = picture.width() * scale, picture.height() * scale
        p.drawPixmap(QRectF((side - w) / 2, (side - h) / 2, w, h), picture, QRectF(picture.rect()))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._grip, self._moved = event.globalPosition().toPoint(), False

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._grip is None:
            return
        now = event.globalPosition().toPoint()
        if not self._moved and (now - self._grip).manhattanLength() < 6:
            return
        self._moved = True
        self.dragged.emit(now - self._grip)
        self._grip = now

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._grip is None:
            return
        moved, self._grip = self._moved, None
        (self.dropped if moved else self.clicked).emit()


class Bar(QWidget):
    """How far the work is. It keeps its place while there is none, so nothing jumps."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(4)
        self._share: float | None = None
        self._tint = QColor(art.TINTS["jarvis"])

    def show_progress(self, share: float | None, tint: QColor) -> None:
        self._share, self._tint = share, tint
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._share is None:
            return
        p = QPainter(self)
        p.fillRect(self.rect(), art.faded(self._tint, 0.2))
        p.fillRect(QRectF(0, 0, self.width() * self._share, self.height()), self._tint)
        p.end()


class MarkButton(QAbstractButton):
    """One of the four identities, as its mark."""

    def __init__(self, identity: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.identity = identity
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setFixedSize(48, 48)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f"{NAMES[identity]}, {ROLES[identity].lower()}")
        self.setToolTip(f"{NAMES[identity]}: {ROLES[identity]}")

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        tint, chosen = QColor(art.TINTS[self.identity]), self.isChecked()
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if chosen or self.underMouse() or self.hasFocus():
            p.setPen(art.faded(tint, 0.9 if chosen else 0.45))
            p.setBrush(art.faded(tint, 0.16 if chosen else 0.07))
            p.drawRoundedRect(box, 5, 5)
        art.mark(
            p, box.adjusted(9, 9, -9, -9), self.identity, art.faded(tint, 1.0 if chosen or self.underMouse() else 0.62)
        )
        p.end()


class Note(QLabel):
    """A notification. A click, or Enter, opens the page that explains it."""

    opened = Signal()

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.opened.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.opened.emit()
        else:
            super().keyPressEvent(event)


def button(text: str, run: Callable[[], Any], *, name: str = "", hint: str = "") -> QToolButton:
    made = QToolButton()
    made.setText(text)
    made.setObjectName(name)
    made.setCursor(Qt.CursorShape.PointingHandCursor)
    if hint:
        made.setToolTip(hint)
        made.setAccessibleName(hint)
    made.clicked.connect(lambda: run())
    return made


def glyph(kind: str, tint: str = INK, size: int = 18) -> QIcon:
    """The few signs on the buttons, drawn so that no picture file and no icon font is needed."""
    picture = QPixmap(size * 2, size * 2)
    picture.fill(Qt.GlobalColor.transparent)
    p = QPainter(picture)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size * 2 / 24, size * 2 / 24)
    p.setPen(art.stroke(QColor(tint), 1.9))
    if kind == "mic":
        p.drawRoundedRect(QRectF(9, 3, 6, 11), 3, 3)
        p.drawArc(QRectF(5.5, 5, 13, 13), 180 * 16, 180 * 16)
        p.drawLine(QPointF(12, 18), QPointF(12, 21))
    elif kind == "send":
        p.drawPolyline([QPointF(5, 12), QPointF(19, 12)])
        p.drawPolyline([QPointF(13, 6), QPointF(19, 12), QPointF(13, 18)])
    elif kind == "close":
        p.drawLine(QPointF(6, 6), QPointF(18, 18))
        p.drawLine(QPointF(18, 6), QPointF(6, 18))
    elif kind == "stop":
        p.setBrush(QColor(tint))
        p.drawRoundedRect(QRectF(7, 7, 10, 10), 1.5, 1.5)
    elif kind == "moon":
        moon = QPainterPath()
        moon.addEllipse(QPointF(12, 12), 8, 8)
        bite = QPainterPath()
        bite.addEllipse(QPointF(16, 9), 7, 7)
        p.fillPath(moon.subtracted(bite), QColor(tint))
    p.end()
    picture.setDevicePixelRatio(2)
    return QIcon(picture)


class Hologram(QWidget):
    """The window. It tells the application what the person wants, and knows nothing about the connection."""

    asked = Signal(str)
    chose = Signal(str)
    listen = Signal()
    hush = Signal()
    opened = Signal(str)
    quieted = Signal()
    read = Signal(list)
    acted = Signal()
    moved = Signal(QPoint)
    resized = Signal(bool)
    menu_wanted = Signal(QPoint)

    def __init__(self, *, on_top: bool = True) -> None:
        super().__init__(None)
        self._open = False
        self._links: list[tuple[str, str]] = []
        self._page_buttons: list[QToolButton] = []
        self._shown: list[str] = []
        self._has_answer = False
        self._pin(on_top)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("APEX-QUANTUM companion")
        self.setStyleSheet(_STYLE)
        self.face = Face(self)
        self.face.clicked.connect(self.toggle)
        self.face.dragged.connect(lambda by: self.move(self.pos() + by))
        self.face.dropped.connect(self._landed)
        self._panel = self._build()
        self._panel.hide()
        self._arrange()

    # Building -------------------------------------------------------------------------------------------------

    def _pin(self, on_top: bool) -> None:
        # "Tool" keeps it out of the task bar, where the icon near the clock stands for it.
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.NoDropShadowWindowHint
        self.setWindowFlags(flags | (Qt.WindowType.WindowStaysOnTopHint if on_top else Qt.WindowType.Widget))

    def keep_on_top(self, on: bool) -> None:
        seen = self.isVisible()
        self._pin(on)
        if seen:
            self.show()

    def _build(self) -> QWidget:
        panel = QWidget(self)
        column = QVBoxLayout(panel)
        column.setContentsMargins(22, 14, 22, 18)
        column.setSpacing(10)

        top = QHBoxLayout()
        name = QLabel("APEX-QUANTUM")
        name.setObjectName("micro")
        self._quiet = button("", self.quieted.emit, name="bare", hint="Quiet mode: only serious alerts")
        self._quiet.setIcon(glyph("moon", FAINT))
        self._quiet.setCheckable(True)
        close = button("", self.toggle, name="bare", hint="Make it small again (Esc)")
        close.setIcon(glyph("close", SOFT))
        top.addWidget(name)
        top.addStretch(1)
        top.addWidget(self._quiet)
        top.addWidget(close)
        column.addLayout(top)

        stage = QWidget()  # The face stands here.
        stage.setFixedHeight(150)
        column.addWidget(stage)
        self._title, self._detail = QLabel(), QLabel()
        for label in (self._title, self._detail):
            label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
        self._title.setFont(_heading(16))
        self._title.setStyleSheet("font-size: 17px; font-weight: 600;")
        self._detail.setObjectName("soft")
        column.addWidget(self._title)
        column.addWidget(self._detail)
        self._bar = Bar()
        column.addWidget(self._bar)

        marks = QHBoxLayout()
        marks.setSpacing(8)
        marks.addStretch(1)
        self._marks = {name: MarkButton(name) for name in NAMES}
        for who, mark in self._marks.items():
            mark.clicked.connect(lambda _=False, chosen=who: self.chose.emit(chosen))
            marks.addWidget(mark)
        marks.addStretch(1)
        self._mark_row = QWidget()
        self._mark_row.setLayout(marks)
        column.addWidget(self._mark_row)

        self._act = button("Connect", self.acted.emit, name="main")
        self._act.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        column.addWidget(self._act)

        self._answer = QTextBrowser()
        self._answer.setOpenLinks(False)
        self._answer.setFrameShape(QTextBrowser.Shape.NoFrame)
        self._answer.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._answer.setAccessibleName("Answer")
        self._answer.hide()
        column.addWidget(self._answer, 1)
        self._ideas = QWidget()
        ideas = QVBoxLayout(self._ideas)
        ideas.setContentsMargins(0, 6, 0, 0)
        ideas.setSpacing(6)
        self._idea_buttons = [QToolButton() for _ in range(3)]
        for idea in self._idea_buttons:
            idea.setObjectName("idea")
            idea.setCursor(Qt.CursorShape.PointingHandCursor)
            idea.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            idea.clicked.connect(partial(self._take, idea))
            ideas.addWidget(idea)
        ideas.addStretch(1)
        column.addWidget(self._ideas, 1)
        self._air = QWidget()
        column.addWidget(self._air, 1)

        self._news = QScrollArea()
        self._news.setWidgetResizable(True)
        self._news.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._news.setMaximumHeight(150)
        column.addWidget(self._news)

        line = QHBoxLayout()
        line.setSpacing(6)
        self.question = QLineEdit()
        self.question.setMaxLength(500)
        self.question.setPlaceholderText("Ask a question")
        self.question.setAccessibleName("Question")
        self.question.returnPressed.connect(self._send)
        self._mic = button("", self.listen.emit, hint="Speak: Windows turns your speech into text")
        self._mic.setIcon(glyph("mic"))
        self._go = button("", self._send, name="main", hint="Send the question")
        self._go.setIcon(glyph("send"))
        line.addWidget(self.question)
        line.addWidget(self._mic)
        line.addWidget(self._go)
        self._line = QWidget()
        self._line.setLayout(line)
        line.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self._line)

        foot = QHBoxLayout()
        foot.setSpacing(6)
        self._money = QLabel()
        self._money.setObjectName("soft")
        foot.addWidget(self._money, 1)
        self._pages = QHBoxLayout()
        self._pages.setSpacing(6)
        foot.addLayout(self._pages)
        column.addLayout(foot)
        self.links([("Workstation", "")])
        return panel

    # Size and place -------------------------------------------------------------------------------------------

    @property
    def is_open(self) -> bool:
        return self._open

    def _arrange(self) -> None:
        self.face.portrait = self._open
        if self._open:
            self.setFixedSize(PANEL)
            self._panel.setGeometry(0, 0, PANEL.width(), PANEL.height())
            self.face.setGeometry((PANEL.width() - 178) // 2, 26, 178, 178)
        else:
            self.setFixedSize(ORB + 88, ORB + CAPTION)
            self.face.setGeometry(44, 0, ORB, ORB)
        self._panel.setVisible(self._open)
        self.face.raise_()

    def toggle(self) -> None:
        """Open the panel, or make it small again. The orb stays where it was."""
        center = self.mapToGlobal(self.face.geometry().center())
        self._open = not self._open
        self._arrange()
        self.move(self._inside(center - self.face.geometry().center()))
        if self._open:
            self.activateWindow()
            self.question.setFocus()
        self.face.show_view(self.face.view)
        self.update()
        self.resized.emit(self._open)

    def _inside(self, corner: QPoint) -> QPoint:
        """The nearest place where the whole window is on a screen."""
        middle = corner + QPoint(self.width() // 2, self.height() // 2)
        screen = QGuiApplication.screenAt(middle) or self.screen() or QGuiApplication.primaryScreen()
        room = screen.availableGeometry()
        return QPoint(max(room.left(), min(corner.x(), room.right() - self.width() + 1)),
                      max(room.top(), min(corner.y(), room.bottom() - self.height() + 1)))  # fmt: skip

    def place(self, x: int | None, y: int | None) -> None:
        """Where it was the last time, or in the lower right corner."""
        room = QGuiApplication.primaryScreen().availableGeometry()
        corner = (
            QPoint(x, y)
            if x is not None and y is not None
            else QPoint(room.right() - self.width() - 12, room.bottom() - self.height() - 12)
        )
        self.move(self._inside(corner))

    def _landed(self) -> None:
        self.move(self._inside(self.pos()))
        self.moved.emit(self.pos())

    # Showing --------------------------------------------------------------------------------------------------

    def show_view(self, view: View, *, money: str = "", quiet: bool = False, identity: str = "jarvis") -> None:
        ready = view.mood not in (Mood.OFFLINE, Mood.UNCONNECTED)
        self.face.show_view(view)
        self._title.setText(_sentence(view.title, 90))
        self._detail.setText(_sentence(view.detail, 170))
        self._money.setText(money)
        self._money.setStyleSheet(
            "color: #ff9aa2; font-weight: 600;" if "REAL MONEY" in money or "stop" in money else ""
        )
        self._marks[identity].setChecked(True)
        self._quiet.setChecked(quiet)
        self._quiet.setIcon(glyph("moon", art.GOLD if quiet else FAINT))
        for item in (self._mark_row, self._line):
            item.setVisible(ready)
        self._bar.show_progress(view.progress, art.tint_of(view))
        for idea, item in zip(IDEAS[identity], self._idea_buttons, strict=True):
            item.setText(idea)
        self._fill()
        self._act.setVisible(view.mood is Mood.UNCONNECTED)
        self.question.setPlaceholderText(f"Ask {NAMES[identity]}")
        busy = view.mood in (Mood.THINKING, Mood.LISTENING, Mood.SPEAKING)
        self._mic.setIcon(glyph("stop", art.GOLD) if view.mood in (Mood.LISTENING, Mood.SPEAKING) else glyph("mic"))
        self._mic.setToolTip("Stop" if busy else "Speak: Windows turns your speech into text")
        self.face.setAccessibleDescription(f"{view.title}. {view.detail}")
        self.update()

    def _fill(self) -> None:
        """What stands in the middle: an answer, else a few questions to start with, else nothing."""
        ready = self.face.view.mood not in (Mood.OFFLINE, Mood.UNCONNECTED)
        ideas = ready and not self._has_answer and not self._shown
        self._answer.setVisible(self._has_answer)
        self._ideas.setVisible(ideas)
        self._air.setVisible(not self._has_answer and not ideas)

    def call_to_act(self, text: str) -> None:
        self._act.setText(text)

    def show_answer(self, question: str, text: str, *, note: str = "", page: str = "") -> None:
        """An answer as plain text. Whatever it holds, nothing in it becomes a link or a picture."""
        self._has_answer = True
        self._fill()
        self._answer.clear()
        cursor = self._answer.textCursor()
        plain = cursor.charFormat()
        quiet, strong = plain, QTextCursor(cursor).charFormat()
        quiet.setForeground(QColor(FAINT))
        if question:
            cursor.insertText(f"{question}\n", quiet)
        strong.setForeground(QColor(INK))
        cursor.insertText(text, strong)
        if note:
            cursor.insertText(f"\n\n{note}", quiet)
        self._answer.moveCursor(QTextCursor.MoveOperation.Start)
        self.links([("Read it all", page), ("Workstation", "")] if page else [("Workstation", "")])

    def links(self, pages: Sequence[tuple[str, str]]) -> None:
        if list(pages) == self._links:
            return
        self._links = list(pages)
        for old in self._page_buttons:
            self._pages.removeWidget(old)
            old.deleteLater()
        self._page_buttons = [
            button(title, partial(self.opened.emit, page), name="bare", hint=f"Open in the browser: {title}")
            for title, page in pages
        ]
        for made in self._page_buttons:
            self._pages.addWidget(made)

    def show_news(self, notes: Sequence[dict[str, Any]]) -> None:
        """The unread notifications, newest first. Each opens its page, and one button marks all as read."""
        ids = [n["id"] for n in notes]
        self._news.setVisible(bool(notes))
        if ids == self._shown:
            return
        self._shown = ids
        self._fill()
        inside = QWidget()
        inside.setObjectName("inside")
        column = QVBoxLayout(inside)
        column.setContentsMargins(0, 0, 6, 0)
        column.setSpacing(4)
        head = QHBoxLayout()
        title = QLabel(f"{len(notes)} NEW")
        title.setObjectName("micro")
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(button("Mark as read", lambda: self.read.emit(ids), name="bare"))
        column.addLayout(head)
        for note in notes:
            text = Note(f"{note['title']}\n{_sentence(note['message'], 150)}")
            text.opened.connect(lambda to=page_of(note["category"]): self.opened.emit(to))
            tint = {"alert": art.RED, "warning": art.AMBER}.get(note["severity"], art.TINTS["jarvis"])
            text.setStyleSheet(
                f"border-left: 2px solid {tint}; padding: 2px 0 4px 9px; font-size: 12px; color: {SOFT};"
            )
            column.addWidget(text)
        column.addStretch(1)
        self._news.setWidget(inside)

    def _take(self, idea: QToolButton) -> None:
        self.asked.emit(idea.text())

    def _send(self) -> None:
        text = " ".join(self.question.text().split())
        if text:
            self.question.clear()
            self.asked.emit(text)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and self._open:
            self.toggle()
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        self.menu_wanted.emit(event.globalPos())

    def closeEvent(self, event: QCloseEvent) -> None:
        # Alt+F4 only hides it. The menu ends the program.
        event.ignore()
        self.hide()

    # Drawing --------------------------------------------------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._open:
            self._glass(p)
        else:
            self._caption(p)
        p.end()

    def _glass(self, p: QPainter) -> None:
        """A dark pane with two cut corners, like the panels of the workstation."""
        tint = art.tint_of(self.face.view)
        box, cut = QRectF(self.rect()).adjusted(3, 3, -3, -3), 20.0
        shape = QPainterPath(QPointF(box.left() + cut, box.top()))
        for x, y in ((box.right(), box.top()), (box.right(), box.bottom() - cut), (box.right() - cut, box.bottom()),
                     (box.left(), box.bottom()), (box.left(), box.top() + cut)):  # fmt: skip
            shape.lineTo(x, y)
        shape.closeSubpath()
        pane = QLinearGradient(box.topLeft(), box.bottomLeft())
        pane.setColorAt(0.0, QColor(16, 36, 62, 240))
        pane.setColorAt(0.4, QColor(8, 20, 38, 244))
        pane.setColorAt(1.0, QColor(5, 12, 25, 248))
        p.fillPath(shape, pane)
        p.save()
        p.setClipPath(shape)
        p.setPen(art.faded(tint, 0.05))
        for x in range(0, self.width(), 24):
            p.drawLine(x, 0, x, self.height())
        for y in range(0, self.height(), 24):
            p.drawLine(0, y, self.width(), y)
        p.restore()
        p.strokePath(shape, art.stroke(art.faded(tint, 0.18), 5))
        p.strokePath(shape, art.stroke(art.faded(tint, 0.75), 1.2))
        p.setPen(art.stroke(tint, 2.4))
        arm = 26.0
        p.drawPolyline([QPointF(box.right() - arm, box.top()), box.topRight(), QPointF(box.right(), box.top() + arm)])
        p.drawPolyline(
            [QPointF(box.left(), box.bottom() - arm), box.bottomLeft(), QPointF(box.left() + arm, box.bottom())]
        )

    def _caption(self, p: QPainter) -> None:
        """A line under the orb, only while there is something to say."""
        view = self.face.view
        if view.mood in (Mood.IDLE, Mood.ASLEEP):
            return
        font = _heading(9)
        text = QFontMetricsF(font).elidedText(view.title, Qt.TextElideMode.ElideRight, self.width() - 26)
        wide = QFontMetricsF(font).horizontalAdvance(text) + 22
        pill = QRectF((self.width() - wide) / 2, ORB + 2, wide, CAPTION - 6)
        tint = art.tint_of(view)
        p.setPen(art.stroke(art.faded(tint, 0.7), 1))
        p.setBrush(QColor(5, 12, 25, 225))
        p.drawRoundedRect(pill, 4, 4)
        p.setFont(font)
        p.setPen(QColor(INK))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)


def _heading(points: int) -> QFont:
    font = QFont()
    font.setFamilies(["Bahnschrift", "Segoe UI Variable Display", "Segoe UI", "Helvetica Neue", "Noto Sans"])
    font.setPointSize(points)
    font.setWeight(QFont.Weight.DemiBold)
    return font
