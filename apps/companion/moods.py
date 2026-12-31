"""What the hologram shows for a given situation. No drawing here, so every rule can be tested without a screen."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Mood(StrEnum):
    OFFLINE = "offline"
    UNCONNECTED = "unconnected"
    ASLEEP = "asleep"
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    WORKING = "working"
    ALERT = "alert"


NAMES = {"jarvis": "JARVIS", "ultron": "ULTRON", "optimus": "OPTIMUS PRIME", "bumblebee": "BUMBLEBEE"}
ROLES = {
    "jarvis": "Coordinator", "ultron": "Engineering and audit", "optimus": "Charts and pictures",
    "bumblebee": "Web research",
}  # fmt: skip
#: Pictures per second. A calm state needs few, and nothing moves while the companion rests.
FRAMES = {
    Mood.OFFLINE: 0, Mood.UNCONNECTED: 4, Mood.ASLEEP: 0, Mood.IDLE: 8, Mood.LISTENING: 24, Mood.THINKING: 24,
    Mood.SPEAKING: 24, Mood.WORKING: 16, Mood.ALERT: 12,
}  # fmt: skip
#: A notification of this kind is shown even in quiet mode.
_SERIOUS = "alert"
#: Where a notification is explained in full.
_PAGES = {"order": "brokers", "broker": "brokers", "paper_trading": "trade"}
_MONEY = {
    "paper": "Paper trading", "practice": "Practice account", "live_read_only": "Real account, read only",
    "live_trading": "REAL MONEY orders allowed",
}  # fmt: skip


@dataclass
class Situation:
    """Everything that decides what is shown."""

    connected: bool = False
    has_key: bool = False
    quiet: bool = False
    listening: bool = False
    speaking: bool = False
    asking: bool = False
    identity: str = "jarvis"
    state: dict[str, Any] = field(default_factory=dict)
    #: The notifications that the person has already seen here.
    seen: set[str] = field(default_factory=set)
    #: The code to compare on the page while the companion is being connected.
    code: str = ""
    #: Why the chosen identity cannot answer yet, such as a missing key.
    missing: str = ""


@dataclass(frozen=True)
class View:
    mood: Mood
    title: str
    detail: str = ""
    #: How far the work is, from 0 to 1.
    progress: float | None = None
    severity: str = ""
    #: Whose colors are used.
    identity: str = "jarvis"


def alarms(now: Situation) -> list[dict[str, Any]]:
    """Unread warnings that were not looked at here. Good news, such as a filled order, does not raise an alarm."""
    return [n for n in now.state.get("notifications", []) if n["id"] not in now.seen and n["severity"] != "info"]


def page_of(category: str) -> str:
    return _PAGES.get(category, "alerts" if category.startswith("monitor") else "dashboard")


def view(now: Situation) -> View:
    """The one state to show. What the person does right now comes first, then what needs them, then work."""
    if now.code:
        return View(
            Mood.UNCONNECTED, now.code, "A page has opened in your browser. If it shows this same code, allow it there."
        )
    if not now.has_key:
        return View(
            Mood.UNCONNECTED, "Not connected", "Connect the companion with your account to see states and ask questions"
        )
    if not now.connected:
        return View(Mood.OFFLINE, "APEX-QUANTUM is not running", "The companion connects by itself once you start it")
    who = now.identity
    if now.listening:
        return View(
            Mood.LISTENING, "Listening", "Windows writes down what you say. Say “Stop listening” to end", identity=who
        )
    if now.speaking:
        return View(Mood.SPEAKING, NAMES[who], "Reading the answer aloud", identity=who)
    waiting = alarms(now)
    serious = next((n for n in waiting if n["severity"] == _SERIOUS), None)
    if serious:
        return View(Mood.ALERT, serious["title"], serious["message"], severity="critical", identity=who)
    work = next(iter(now.state.get("work", [])), None)
    if work:
        asked = [m for m in work.get("asking", []) if m in NAMES]
        names = f" ({', '.join(NAMES[m] for m in asked)})" if asked else ""
        done = work["done"] / work["of"] if work.get("of") else None
        only = asked[0] if len(asked) == 1 else who
        return View(Mood.WORKING, work["step"] + names, work["title"], progress=done, identity=only)
    if now.asking:
        return View(Mood.THINKING, "Thinking", "Choosing agents and checking what they say", identity=who)
    if waiting and not now.quiet:
        return View(Mood.ALERT, waiting[0]["title"], waiting[0]["message"], severity="warning", identity=who)
    if now.quiet:
        return View(Mood.ASLEEP, "Quiet", "Only serious alerts wake me", identity=who)
    return View(Mood.IDLE, NAMES[who], now.missing or ROLES[who], identity=who)


def money(state: dict[str, Any]) -> str:
    """What kind of money an order could use, and whether everything is stopped."""
    text = _MONEY.get(state.get("money", "paper"), "Paper trading")
    return f"{text}, emergency stop is on" if state.get("stopped") else text


def wait_before_asking_again(now: Situation, failures: int, *, open_panel: bool) -> float:
    """Seconds until the next look at the application: often while something happens, rarely while nothing does."""
    if failures:
        return min(30.0, 2.0 * 2 ** min(failures - 1, 4))
    if now.state.get("work") or now.asking:
        return 1.0
    if now.quiet:
        return 20.0
    return 3.0 if open_panel else 5.0
