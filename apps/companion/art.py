"""Draws the hologram, the four marks, and their faces.

All of it is vector work made for this application. The faces are robots of our own: they are not the figures from any
film or toy, whose artwork belongs to other companies. A person can put their own pictures in their place.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient

from apps.companion.moods import Mood, View

TINTS = {"jarvis": "#58d0ff", "ultron": "#ff6b78", "optimus": "#6f9bff", "bumblebee": "#ffc845"}
GOLD, RED, AMBER, GREY, LIGHT = "#ffc56e", "#ff5a67", "#ffb454", "#71809a", "#e8f8ff"
TURN = 2 * math.pi
#: How fast it turns, how much it breathes, and how bright it is.
_LIFE = {
    Mood.OFFLINE: (0.0, 0.0, 0.40), Mood.UNCONNECTED: (0.05, 0.02, 0.6), Mood.ASLEEP: (0.0, 0.0, 0.45),
    Mood.IDLE: (0.07, 0.03, 0.9), Mood.LISTENING: (0.12, 0.07, 1.0), Mood.THINKING: (0.42, 0.05, 1.0),
    Mood.SPEAKING: (0.16, 0.06, 1.0), Mood.WORKING: (0.26, 0.04, 1.0), Mood.ALERT: (0.2, 0.08, 1.0),
}  # fmt: skip


def _sphere(count: int) -> list[tuple[float, float, float]]:
    golden = math.pi * (3 - math.sqrt(5))
    points = []
    for i in range(count):
        y = 1 - 2 * (i + 0.5) / count
        r = math.sqrt(1 - y * y)
        points.append((math.cos(golden * i) * r, y, math.sin(golden * i) * r))
    return points


_POINTS = _sphere(120)


def tint_of(view: View) -> QColor:
    if view.mood is Mood.ALERT:
        return QColor(RED if view.severity == "critical" else AMBER)
    if view.mood is Mood.LISTENING:
        return QColor(GOLD)
    if view.mood in (Mood.OFFLINE, Mood.UNCONNECTED):
        return QColor(GREY)
    return QColor(TINTS.get(view.identity, TINTS["jarvis"]))


def faded(color: QColor, share: float) -> QColor:
    found = QColor(color)
    found.setAlphaF(max(0.0, min(1.0, share)))
    return found


def stroke(color: QColor, width: float) -> QPen:
    return QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def _arc(p: QPainter, c: QPointF, r: float, start: float, length: float) -> None:
    """A part of a circle. Both values are in turns, clockwise from the right."""
    p.drawArc(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), round(-start * 5760), round(-length * 5760))


def orb(p: QPainter, size: float, view: View, t: float, level: float = 0.0) -> None:
    """The hologram for one moment. ``t`` is in seconds and ``level`` is how loud the voice is, from 0 to 1."""
    speed, breath, bright = _LIFE[view.mood]
    tint, c = tint_of(view), QPointF(size / 2, size / 2)
    r = size * 0.255 * (1 + breath * math.sin(t * 2.2) + 0.12 * level)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    # A dark ground first, so that the light stands out on a bright desktop too.
    ground = QRadialGradient(c, size * 0.44)
    ground.setColorAt(0.0, QColor(4, 10, 22, 235))
    ground.setColorAt(0.62, QColor(4, 10, 22, 205))
    ground.setColorAt(1.0, QColor(4, 10, 22, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ground)
    p.drawEllipse(c, size * 0.44, size * 0.44)
    glow = QRadialGradient(c, size * 0.5)
    glow.setColorAt(0.0, faded(tint, 0.42 * bright))
    glow.setColorAt(0.5, faded(tint, 0.15 * bright))
    glow.setColorAt(1.0, faded(tint, 0.0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(glow)
    p.drawEllipse(c, size * 0.5, size * 0.5)

    glass = QRadialGradient(QPointF(c.x() - r * 0.3, c.y() - r * 0.4), r * 1.5)
    glass.setColorAt(0.0, faded(QColor(LIGHT), 0.34 * bright))
    glass.setColorAt(0.35, faded(tint, 0.26 * bright))
    glass.setColorAt(1.0, QColor(4, 10, 22, round(225 * min(1.0, bright + 0.2))))
    p.setBrush(glass)
    p.drawEllipse(c, r, r)

    spin = t * speed * TURN
    turn_x, turn_y = math.cos(spin), math.sin(spin)
    for x, y, z in _POINTS:
        across, depth = x * turn_x + z * turn_y, z * turn_x - x * turn_y
        near = (depth + 1) / 2
        dot = size * (0.0045 + 0.0085 * near)
        p.setBrush(faded(QColor(LIGHT) if near > 0.82 else tint, (0.12 + 0.88 * near) * bright))
        p.drawEllipse(QPointF(c.x() + across * r * 0.94, c.y() + (y * 0.97 + depth * 0.12) * r * 0.94), dot, dot)

    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(stroke(faded(tint, 0.85 * bright), size * 0.014))
    for start in (0.02, 0.36, 0.70):
        _arc(p, c, r * 1.22, start + spin / TURN * 0.6, 0.26)
    p.setPen(stroke(faded(tint, 0.35 * bright), size * 0.008))
    for start in (0.1, 0.6):
        _arc(p, c, r * 1.36, start - spin / TURN, 0.3)
    _EXTRAS.get(view.mood, _nothing)(p, c, r, size, view, t, level)


def ring(p: QPainter, size: float, view: View, t: float, level: float = 0.0) -> None:
    """Only what surrounds the orb, for a picture of the person's own in the middle."""
    _, _, bright = _LIFE[view.mood]
    tint, c, r = tint_of(view), QPointF(size / 2, size / 2), size * 0.255
    glow = QRadialGradient(c, size * 0.5)
    glow.setColorAt(0.55, faded(tint, 0.3 * bright))
    glow.setColorAt(1.0, faded(tint, 0.0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(glow)
    p.drawEllipse(c, size * 0.5, size * 0.5)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(stroke(faded(tint, 0.85 * bright), size * 0.014))
    p.drawEllipse(c, size * 0.31, size * 0.31)
    _EXTRAS.get(view.mood, _nothing)(p, c, r, size, view, t, level)


Extra = Callable[[QPainter, QPointF, float, float, View, float, float], None]


def _nothing(p: QPainter, c: QPointF, r: float, size: float, view: View, t: float, level: float) -> None: ...


def _rings(p: QPainter, c: QPointF, r: float, size: float, view: View, t: float, level: float) -> None:
    for n in range(3):
        phase = (t * 0.7 + n / 3) % 1
        p.setPen(stroke(faded(QColor(GOLD), (1 - phase) * 0.9), size * 0.016 * (1.4 - phase)))
        p.drawEllipse(c, r * (1.15 + 0.72 * phase), r * (1.15 + 0.72 * phase))


def _dashes(p: QPainter, c: QPointF, r: float, size: float, view: View, t: float, level: float) -> None:
    tint = tint_of(view)
    for n in range(14):
        p.setPen(stroke(faded(tint, 0.15 + 0.85 * (n / 14)), size * 0.024))
        _arc(p, c, r * 1.58, n / 14 + t * 0.55, 0.035)


def _spokes(p: QPainter, c: QPointF, r: float, size: float, view: View, t: float, level: float) -> None:
    tint = tint_of(view)
    for n in range(44):
        wave = 0.5 + 0.5 * math.sin(n * 2.7 + t * 9) * math.sin(n * 0.9 - t * 5)
        reach = r * (1.5 + (0.08 + 0.42 * level) * wave)
        a = n / 44 * TURN
        p.setPen(stroke(faded(tint, 0.5 + 0.5 * wave), size * 0.014))
        p.drawLine(QPointF(c.x() + math.cos(a) * r * 1.46, c.y() + math.sin(a) * r * 1.46),
                   QPointF(c.x() + math.cos(a) * reach, c.y() + math.sin(a) * reach))  # fmt: skip


def _progress(p: QPainter, c: QPointF, r: float, size: float, view: View, t: float, level: float) -> None:
    tint = tint_of(view)
    p.setPen(stroke(faded(tint, 0.2), size * 0.026))
    p.drawEllipse(c, r * 1.6, r * 1.6)
    p.setPen(stroke(tint, size * 0.032))
    if view.progress is None:
        _arc(p, c, r * 1.6, t * 0.5, 0.2)
    else:
        _arc(p, c, r * 1.6, -0.25, max(0.02, view.progress))


def _badge(p: QPainter, c: QPointF, r: float, color: QColor) -> QPointF:
    at = QPointF(c.x() + r * 1.08, c.y() - r * 1.08)
    p.setPen(stroke(QColor(4, 10, 22), r * 0.09))
    p.setBrush(color)
    p.drawEllipse(at, r * 0.36, r * 0.36)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(stroke(QColor(4, 10, 22), r * 0.11))
    return at


def _alarm(p: QPainter, c: QPointF, r: float, size: float, view: View, t: float, level: float) -> None:
    tint, phase = tint_of(view), (t * 0.9) % 1
    p.setPen(stroke(faded(tint, 1 - phase), size * 0.022))
    p.drawEllipse(c, r * (1.3 + 0.55 * phase), r * (1.3 + 0.55 * phase))
    at = _badge(p, c, r, tint)
    p.drawLine(QPointF(at.x(), at.y() - r * 0.19), QPointF(at.x(), at.y() + r * 0.04))
    p.drawPoint(QPointF(at.x(), at.y() + r * 0.2))


def _plus(p: QPainter, c: QPointF, r: float, size: float, view: View, t: float, level: float) -> None:
    at, arm = _badge(p, c, r, QColor(TINTS["jarvis"])), r * 0.17
    p.drawLine(QPointF(at.x() - arm, at.y()), QPointF(at.x() + arm, at.y()))
    p.drawLine(QPointF(at.x(), at.y() - arm), QPointF(at.x(), at.y() + arm))


def _cross(p: QPainter, c: QPointF, r: float, size: float, view: View, t: float, level: float) -> None:
    at, arm = _badge(p, c, r, QColor(GREY)), r * 0.13
    p.drawLine(QPointF(at.x() - arm, at.y() - arm), QPointF(at.x() + arm, at.y() + arm))
    p.drawLine(QPointF(at.x() - arm, at.y() + arm), QPointF(at.x() + arm, at.y() - arm))


def _moon(p: QPainter, c: QPointF, r: float, size: float, view: View, t: float, level: float) -> None:
    at = QPointF(c.x() + r * 1.0, c.y() - r * 1.0)
    whole, bite = QPainterPath(), QPainterPath()
    whole.addEllipse(at, r * 0.34, r * 0.34)
    bite.addEllipse(QPointF(at.x() + r * 0.17, at.y() - r * 0.1), r * 0.3, r * 0.3)
    p.fillPath(whole.subtracted(bite), QColor(GOLD))


_EXTRAS: dict[Mood, Extra] = {
    Mood.LISTENING: _rings, Mood.THINKING: _dashes, Mood.SPEAKING: _spokes, Mood.WORKING: _progress,
    Mood.ALERT: _alarm, Mood.UNCONNECTED: _plus, Mood.OFFLINE: _cross, Mood.ASLEEP: _moon,
}  # fmt: skip


# The marks and the faces, on a grid of 64 units ------------------------------------------------------------------


def _shape(points: Sequence[tuple[float, float]], *, closed: bool = True) -> QPainterPath:
    path = QPainterPath(QPointF(*points[0]))
    for point in points[1:]:
        path.lineTo(QPointF(*point))
    if closed:
        path.closeSubpath()
    return path


def _regular(cx: float, cy: float, r: float, sides: int, turn: float) -> QPainterPath:
    return _shape([(cx + r * math.cos((turn + i / sides) * TURN), cy + r * math.sin((turn + i / sides) * TURN))
                   for i in range(sides)])  # fmt: skip


def mark(p: QPainter, box: QRectF, identity: str, color: QColor) -> None:
    """The same marks as on the page of the council."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(box.topLeft())
    p.scale(box.width() / 64, box.height() / 64)
    p.setPen(stroke(color, 2.4))
    c = QPointF(32, 32)
    if identity == "ultron":
        p.drawPath(_regular(32, 32, 28, 6, 1 / 6))
        p.drawPath(_regular(32, 32, 19, 6, 0))
        p.setPen(stroke(color, 4))
        p.drawPath(_shape([(22, 32), (29, 39), (42, 25)], closed=False))
    elif identity == "optimus":
        eye = QPainterPath(QPointF(4, 32))
        eye.cubicTo(10, 18.5, 20.5, 12, 32, 12)
        eye.cubicTo(43.5, 12, 54, 18.5, 60, 32)
        eye.cubicTo(54, 45.5, 43.5, 52, 32, 52)
        eye.cubicTo(20.5, 52, 10, 45.5, 4, 32)
        p.drawPath(eye)
        for x, top, bottom in ((25, 27, 41), (32, 22, 40), (39, 25, 38)):
            p.drawLine(QPointF(x, top), QPointF(x, bottom))
    elif identity == "bumblebee":
        p.drawPath(_regular(32, 32, 13, 6, 1 / 6))
        for r, start in ((21, 0.02), (21, 0.52), (28, 0.27), (28, 0.77)):
            _arc(p, c, r, start, 0.22)
        p.setBrush(color)
        for r, turn in ((28, 0.02), (28, 0.52), (21, 0.27), (21, 0.77)):
            p.drawEllipse(QPointF(32 + r * math.cos(turn * TURN), 32 + r * math.sin(turn * TURN)), 1.6, 1.6)
    else:
        for start in (0.03, 0.36, 0.69):
            _arc(p, c, 27, start, 0.27)
        _arc(p, c, 18.5, 0.1, 0.45)
        p.drawEllipse(c, 10, 10)
        p.setBrush(color)
        p.drawEllipse(c, 4, 4)
    p.restore()


def _plate(p: QPainter, path: QPainterPath, tint: QColor, strength: float = 0.2, width: float = 1.1) -> None:
    box = path.boundingRect()
    metal = QLinearGradient(box.topLeft(), box.bottomRight())
    metal.setColorAt(0.0, faded(tint, strength * 1.7))
    metal.setColorAt(0.5, faded(tint, strength * 0.55))
    metal.setColorAt(1.0, faded(tint, strength * 1.2))
    p.fillPath(path, QBrush(metal))
    p.strokePath(path, stroke(faded(tint, 0.25), width * 3.2))
    p.strokePath(path, stroke(faded(tint, 0.95), width))


def _lit(p: QPainter, path: QPainterPath, tint: QColor, share: float = 1.0) -> None:
    p.fillPath(path, faded(QColor(LIGHT), 0.9 * share))
    p.strokePath(path, stroke(faded(tint, 0.45 * share), 3.4))


def _voice_bars(level: float, t: float, count: int) -> list[float]:
    """How far each bar of the mouth is open. Nearly closed while nothing is said."""
    return [0.12 + level * (0.35 + 0.65 * abs(math.sin(t * 11 + i * 1.7))) for i in range(count)]


def face(p: QPainter, box: QRectF, view: View, t: float, level: float = 0.0) -> None:
    """The face of the chosen identity. Its eyes blink, and the part that speaks moves with the voice."""
    if view.identity == "jarvis" or view.mood in (Mood.OFFLINE, Mood.UNCONNECTED):
        side = min(box.width(), box.height())
        p.save()
        p.translate(box.center().x() - side / 2, box.center().y() - side / 2)
        orb(p, side, view, t, level)
        p.restore()
        return
    tint = tint_of(view) if view.mood is Mood.ALERT else QColor(TINTS[view.identity])
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    glow = QRadialGradient(box.center(), box.width() * 0.5)
    glow.setColorAt(0, faded(tint, 0.26))
    glow.setColorAt(1, faded(tint, 0))
    p.fillRect(box, glow)
    side = min(box.width(), box.height())
    p.translate(box.center().x() - side / 2, box.center().y() - side / 2)
    p.scale(side / 64, side / 64)
    blink = 0.12 if (t % 4.7) < 0.14 else 1.0
    {"ultron": _engineer, "optimus": _observer, "bumblebee": _scout}[view.identity](p, tint, t, level, blink)
    p.restore()


def _engineer(p: QPainter, tint: QColor, t: float, level: float, blink: float) -> None:
    """A gauge with a visor: one light that sweeps along a scale, like a machine that measures."""
    _plate(p, _shape([(20, 7), (44, 7), (53, 20), (51, 42), (40, 57), (24, 57), (13, 42), (11, 20)]), tint)
    _plate(p, _shape([(22, 11), (42, 11), (46, 18), (18, 18)]), tint, 0.3, 0.8)
    visor = _shape([(15, 24), (49, 24), (46, 32), (18, 32)])
    p.fillPath(visor, QColor(3, 8, 18, 235))
    p.strokePath(visor, stroke(tint, 1.0))
    at = 32 + 12 * math.sin(t * 1.5)
    light = QPainterPath()
    light.addRoundedRect(QRectF(at - 4, 28 - 2.4 * blink, 8, 4.8 * blink), 1.2, 1.2)
    p.save()
    p.setClipPath(visor)
    _lit(p, light, tint)
    p.restore()
    p.setPen(stroke(faded(tint, 0.6), 0.7))
    for x in range(18, 48, 3):
        p.drawLine(QPointF(x, 34.5), QPointF(x, 36.5 if x % 2 else 35.6))
    for i, open_ in enumerate(_voice_bars(level, t, 7)):
        bar = QPainterPath()
        bar.addRoundedRect(QRectF(23.2 + i * 2.6, 46 - 5 * open_, 1.5, 10 * open_), 0.7, 0.7)
        _lit(p, bar, tint, 0.55 + 0.45 * open_)


def _observer(p: QPainter, tint: QColor, t: float, level: float, blink: float) -> None:
    """Two camera lenses under a broad brow, with a chart between them: the one that looks at pictures."""
    _plate(p, _shape([(14, 13), (50, 13), (56, 26), (52, 46), (42, 56), (22, 56), (12, 46), (8, 26)]), tint)
    _plate(p, _shape([(17, 9), (47, 9), (51, 18), (13, 18)]), tint, 0.34, 0.9)
    for x in (21, 43):
        lens = QPainterPath()
        lens.addEllipse(QPointF(x, 29), 8.2, 8.2)
        p.fillPath(lens, QColor(3, 8, 18, 235))
        p.strokePath(lens, stroke(tint, 1.3))
        p.setPen(stroke(faded(tint, 0.55), 0.7))
        for n in range(6):
            a = (n / 6 + t * 0.05) * TURN
            p.drawLine(
                QPointF(x + 4 * math.cos(a), 29 + 4 * math.sin(a)),
                QPointF(x + 7.4 * math.cos(a + 0.7), 29 + 7.4 * math.sin(a + 0.7)),
            )
        pupil = QPainterPath()
        pupil.addEllipse(QPointF(x + 0.9 * math.sin(t * 0.8), 29), 3.1, 3.1 * blink)
        _lit(p, pupil, tint)
    p.setPen(stroke(tint, 1.1))
    for at, top, bottom in ((29.8, 27, 34), (32, 23, 31), (34.2, 25, 33)):
        p.drawLine(QPointF(at, top), QPointF(at, bottom))
    for i, open_ in enumerate(_voice_bars(level, t, 4)):
        width = 9 + 13 * open_
        slat = QPainterPath()
        slat.addRoundedRect(QRectF(32 - width / 2, 42 + i * 3, width, 1.5), 0.7, 0.7)
        _lit(p, slat, tint, 0.5 + 0.5 * open_)


def _scout(p: QPainter, tint: QColor, t: float, level: float, blink: float) -> None:
    """A round scout with feelers and honeycomb eyes: the one that flies out and brings back what it found."""
    p.setPen(stroke(tint, 1.2))
    for side in (-1, 1):
        sway = math.sin(t * 1.9 + side) * 1.4
        feeler = QPainterPath(QPointF(32 + side * 7, 15))
        feeler.quadTo(32 + side * 10, 7, 32 + side * 17 + sway, 6)
        p.drawPath(feeler)
        tip = QPainterPath()
        tip.addEllipse(QPointF(32 + side * 17 + sway, 6), 1.9, 1.9)
        _lit(p, tip, tint, 0.6 + 0.4 * abs(math.sin(t * 2.4)))
    head = QPainterPath()
    head.addRoundedRect(QRectF(11, 14, 42, 41), 19, 19)
    _plate(p, head, tint)
    for side in (-1, 1):
        x = 32 + side * 9.8
        eye = _regular(x, 30, 8, 6, 0)
        p.fillPath(eye, QColor(3, 8, 18, 235))
        p.strokePath(eye, stroke(tint, 1.2))
        for dx, dy in ((0, 0), (3.6, 2.1), (3.6, -2.1), (0, 4.2), (0, -4.2), (-3.6, 2.1), (-3.6, -2.1)):
            near = 0.35 + 0.65 * abs(math.sin(t * 1.3 + dx + dy * 0.7))
            _lit(p, _regular(x + dx * 0.95, 30 + dy * 0.95 * blink, 1.5, 6, 0), tint, near * blink)
    wave = QPainterPath(QPointF(22, 46))
    for i in range(1, 21):
        wave.lineTo(
            QPointF(22 + i, 46 + (0.5 + 3.8 * level) * math.sin(i * 1.05 + t * 10) * math.sin(i / 20 * math.pi))
        )
    p.strokePath(wave, stroke(faded(tint, 0.4), 3))
    p.strokePath(wave, stroke(QColor(LIGHT), 1.1))
