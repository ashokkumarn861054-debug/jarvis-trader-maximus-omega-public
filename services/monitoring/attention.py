"""What the person who runs this server has to look at now, and what to do about it.

``findings`` turns plain facts into findings by fixed rules. Every finding says what to do, and ``docs/OPERATIONS.md``
has a chapter for each. The background job ``attention`` tells the administrators about the serious ones, once a day at
most for each.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from core.configuration.settings import Settings
from core.observability import TRACE, TraceLog
from infrastructure.backup import DailyBackup
from infrastructure.database.models import (
    BrokerAccountRecord,
    KillSwitchRecord,
    NotificationRecord,
    OrderIntentRecord,
    SetAsideRecord,
    UserRecord,
)
from infrastructure.database.session import DatabaseManager
from services.accounts.permissions import ADMIN, role_scopes
from services.brokers.accounts import CONNECTED
from services.jobs.leases import JobLeases
from services.monitoring.machine import resources
from services.monitoring.notifications import notify

#: Something is wrong and somebody has to act.
ACT = "act"
#: Worth knowing. It either passes by itself or can wait.
WATCH = "watch"

_KEPT_SECONDS = 20.0
_LOOK_BACK = 900.0
_CATEGORY = "system"
_MB, _GB = 1_000_000, 1_000_000_000


@dataclass(frozen=True)
class Kind:
    """One kind of finding: how serious it is, its name, which is also its chapter in the runbook, and what to do."""

    level: str
    title: str
    action: str


KINDS: dict[str, Kind] = {
    "audit_changed": Kind(
        ACT, "The audit log was changed from outside",
        "Press the emergency stop. Keep a copy of the data folder, find out who could open the database, and restore "
        "the newest backup from before the change.",
    ),
    "worker_stopped": Kind(
        ACT, "The background work has stopped",
        "Start the server again. Until then no alert, stop-loss, or waiting paper order is checked.",
    ),
    "job_failing": Kind(
        WATCH, "A background job fails",
        "It is tried again by itself. If the reason stays the same, it says where to look: a source, a broker, or the "
        "disk.",
    ),
    "job_late": Kind(
        ACT, "A background job is late",
        "The server is too busy or was asleep. If this stays for more than a few minutes, start the server again.",
    ),
    "no_prices": Kind(
        ACT, "No price source answers",
        "Check the internet connection, then press “Test all now” under Price sources. Old prices are marked as "
        "cached, and no order, alert, or paper fill uses them.",
    ),
    "source_failing": Kind(
        WATCH, "A price source does not work",
        "Nothing has to be done while another source covers the market. The reason says whether it is the key, the "
        "limit, or the service.",
    ),
    "prices_set_aside": Kind(
        WATCH, "Many prices were set aside today",
        "Compare one of them with the exchange's own page. If the source was wrong, nothing has to be done. If the "
        "price was right, press “Use it” beside it under “Prices set aside”.",
    ),
    "model_failing": Kind(
        WATCH, "An AI model does not answer",
        "Check the key and the balance at its provider. Everything goes on with fixed rules in the meantime.",
    ),
    "ai_budget": Kind(
        WATCH, "Today's AI budget is nearly used up",
        "Calls stop at the limit by themselves and start again on the next day (UTC). Raise the limit only if you "
        "want to spend more.",
    ),
    "agents_waiting": Kind(
        WATCH, "Agents wait for their turn",
        "It passes when the running ones have finished. If it stays, look at the processor and the memory below.",
    ),
    "agents_failing": Kind(
        WATCH, "Many agents fail",
        "Look for the common reason under “Recent problems”. Most often it is a price source.",
    ),
    "broker_differs": Kind(
        ACT, "A broker's records differ from ours",
        "New orders for the account stay blocked. Open it on the Brokers page, compare each line with the broker's own "
        "app, and take over the broker's numbers only when you know where the difference comes from.",
    ),
    "broker_silent": Kind(
        ACT, "A broker account could not be compared",
        "Look for your orders in the broker's own app. Nothing is sent again by itself, and new orders wait until the "
        "records were compared.",
    ),
    "order_uncertain": Kind(
        ACT, "The fate of an order is unknown",
        "Do not send it again. Look for it in the broker's own app. The server goes on asking the broker and closes "
        "the question by itself when it finds the order.",
    ),
    "stop_active": Kind(
        WATCH, "An emergency stop is on",
        "No new order is possible where it applies. It stays on until somebody turns it off on the Brokers page.",
    ),
    "disk_low": Kind(
        ACT, "The disk is nearly full",
        "Free some space. With a full disk the server cannot store orders, audit entries, or backups.",
    ),
    "memory_low": Kind(
        WATCH, "Little memory is free",
        "Close other programs, and test one strategy at a time.",
    ),
    "processor_busy": Kind(
        WATCH, "The processor is busy",
        "It is most often a strategy test or many agents at once, and passes by itself.",
    ),
    "database_slow": Kind(
        WATCH, "The database answers slowly",
        "Look for a full or slow disk, and for a virus scanner that checks the data folder at every write.",
    ),
    "no_backup": Kind(
        WATCH, "The newest backup is old",
        "Press “Back up now” under “This computer”. If that fails, it says why, most often because the disk is full.",
    ),
    "news_failing": Kind(
        WATCH, "A news source cannot be read",
        "It is tried again less and less often. If its publisher moved the feed, a newer version of this program is "
        "needed. It can be switched off on the News page.",
    ),
    "calendar_ends": Kind(
        WATCH, "The calendar of official dates ends soon",
        "Newer dates come with a newer version of this program. Until then enter an important date on the News page.",
    ),
}  # fmt: skip


@dataclass(frozen=True)
class Facts:
    """Everything the rules look at. The defaults describe a server where all is well."""

    now: datetime
    audit_valid: bool | None = True
    worker: str = "running"
    jobs: Sequence[dict[str, Any]] = ()
    #: How often each job should run, in seconds.
    rhythm: dict[str, float] = field(default_factory=dict)
    sources: Sequence[dict[str, Any]] = ()
    set_aside_today: int = 0
    models: Sequence[dict[str, Any]] = ()
    ai_budget_usd: float = 0.0
    ai_spent_usd: float = 0.0
    agent_queues: dict[str, dict[str, int]] = field(default_factory=dict)
    #: Runs of agents in the last quarter of an hour, and how many of them broke.
    agent_runs: tuple[int, int] = (0, 0)
    #: Connected accounts: the broker, whether the records differ, and when they were last compared.
    accounts: Sequence[tuple[str, bool, datetime | None]] = ()
    uncertain_orders: int = 0
    stops: int = 0
    machine: dict[str, Any] = field(default_factory=dict)
    database_ms: float = 0.0
    backup_is_on: bool = False
    newest_backup: datetime | None = None
    first_account_at: datetime | None = None
    news: Sequence[dict[str, Any]] = ()
    calendar: Sequence[dict[str, Any]] = ()


def _finding(kind: str, detail: str) -> dict[str, str]:
    known = KINDS[kind]
    return {"id": kind, "level": known.level, "title": known.title, "detail": detail, "action": known.action}


def _several(count: int, one: str, many: str) -> str:
    return f"1 {one}" if count == 1 else f"{count} {many}"


def _work(f: Facts) -> list[dict[str, str]]:
    out = []
    if f.audit_valid is False:
        out.append(_finding("audit_changed", "An entry is missing, or it is not the one that was written."))
    if f.worker == "stopped":
        out.append(_finding("worker_stopped", "It has not reported for more than ten minutes."))
    failing = [j for j in f.jobs if j["last_status"] == "failed"]
    if failing:
        told = "; ".join(f"{j['name'].replace('_', ' ')}: {j['last_detail'] or 'no reason given'}" for j in failing[:4])
        out.append(_finding("job_failing", told))
    if f.worker == "running":
        late = [
            j["name"].replace("_", " ")
            for j in f.jobs
            if j["name"] in f.rhythm and j["last_started_at"] is not None
            and f.now - datetime.fromisoformat(j["last_started_at"]) > timedelta(seconds=3 * f.rhythm[j["name"]] + 600)
        ]  # fmt: skip
        if late:
            out.append(_finding("job_late", f"Not run in time: {', '.join(late[:6])}."))
    return out


def _outside(f: Facts) -> list[dict[str, str]]:
    out = []
    set_up = [s for s in f.sources if s["status"] not in ("not_configured", "simulated", "not_tested")]
    broken = [s for s in set_up if s["status"] in ("failing", "paused")]
    if set_up and len(broken) == len(set_up):
        out.append(_finding("no_prices", "; ".join(str(s["detail"]) for s in broken[:3])))
    elif broken:
        told = "; ".join(f"{s['title']}: {s['detail']}" for s in broken[:3])
        out.append(_finding("source_failing", told))
    if f.set_aside_today >= 20:
        out.append(_finding("prices_set_aside", f"{f.set_aside_today} since yesterday at this time."))
    silent = [m for m in f.models if m["status"] in ("failing", "paused")]
    if silent:
        told = "; ".join(f"{m['title']}: {m['detail'] or 'paused after repeated errors'}" for m in silent[:3])
        out.append(_finding("model_failing", told))
    if f.ai_budget_usd > 0 and f.ai_spent_usd >= 0.8 * f.ai_budget_usd:
        out.append(_finding("ai_budget", f"${f.ai_spent_usd:.2f} of ${f.ai_budget_usd:.2f} are spent."))
    waiting = {n: q["waiting"] for n, q in f.agent_queues.items() if q["waiting"] > 4 * max(1, q["workers"])}
    if waiting:
        out.append(_finding("agents_waiting", f"{_several(sum(waiting.values()), 'run waits', 'runs wait')}."))
    runs, broke = f.agent_runs
    if runs >= 10 and broke > runs / 4:
        out.append(_finding("agents_failing", f"{broke} of {runs} runs in the last quarter of an hour."))
    bad_news = [n for n in f.news if n["in_use"] and n["failures"] >= 3]
    if bad_news:
        out.append(_finding("news_failing", "; ".join(f"{n['title']}: {n['error']}" for n in bad_news[:3])))
    ends = [c for c in f.calendar if c["ends_soon"]]
    if ends:
        told = "; ".join(f"{c['title']} until {c['known_until']}" for c in ends[:4])
        out.append(_finding("calendar_ends", f"Known are: {told}."))
    return out


def _orders(f: Facts) -> list[dict[str, str]]:
    out = []
    if f.uncertain_orders:
        sent = _several(f.uncertain_orders, "order was sent without", "orders were sent without")
        out.append(_finding("order_uncertain", f"{sent} a clear answer from the broker."))
    differ = sorted({broker for broker, differs, _ in f.accounts if differs})
    if differ:
        out.append(_finding("broker_differs", f"Accounts at {', '.join(differ)}."))
    old = f.now - timedelta(minutes=20)
    silent = sorted({broker for broker, _, seen in f.accounts if seen is None or seen < old})
    if silent:
        out.append(_finding("broker_silent", f"No comparison in the last 20 minutes: {', '.join(silent)}."))
    if f.stops:
        out.append(_finding("stop_active", f"{_several(f.stops, 'stop is', 'stops are')} on."))
    return out


def _computer(f: Facts) -> list[dict[str, str]]:
    out = []
    m = f.machine
    free, whole = m.get("disk_free_bytes"), m.get("disk_total_bytes")
    if free is not None and whole and (free < _GB or free < 0.02 * whole):
        out.append(_finding("disk_low", f"{free / _GB:.1f} GB are free."))
    available, total = m.get("memory_available_bytes"), m.get("memory_total_bytes")
    if available is not None and total and (available < 300 * _MB or available < 0.05 * total):
        out.append(_finding("memory_low", f"{available / _MB:,.0f} MB of {total / _GB:.1f} GB are free."))
    load = m.get("load_1m")
    over = load is not None and load > 2.0 * m.get("cpu_count", 1)
    if over or (m.get("cpu_busy") or 0.0) > 0.95:
        busy = m.get("cpu_busy")
        out.append(
            _finding("processor_busy", f"{busy:.0%} in use." if busy is not None else f"The load is {load:.1f}.")
        )
    if f.database_ms > 250:
        out.append(_finding("database_slow", f"One short question took {f.database_ms:.0f} ms."))
    # A new installation gets a day before it is told that it has no backup.
    old_enough = f.first_account_at is not None and f.now - f.first_account_at > timedelta(days=2)
    if f.backup_is_on and old_enough and (f.newest_backup is None or f.now - f.newest_backup > timedelta(days=3)):
        when = f"It is from {f.newest_backup:%d %B %Y}." if f.newest_backup else "There is none yet."
        out.append(_finding("no_backup", when))
    return out


def findings(facts: Facts) -> list[dict[str, str]]:
    """What needs attention, the serious things first."""
    found = [*_orders(facts), *_work(facts), *_outside(facts), *_computer(facts)]
    return sorted(found, key=lambda x: x["level"] != ACT)


@dataclass(frozen=True)
class Parts:
    """Where the facts come from. Each answers quickly and without asking anything outside this server."""

    worker: Callable[[], str]
    audit_valid: Callable[[], bool | None]
    rhythm: dict[str, float]
    sources: Callable[[], list[dict[str, Any]]]
    ai: Callable[[], dict[str, Any]]
    agent_queues: Callable[[], dict[str, dict[str, int]]]
    news: Callable[[], list[dict[str, Any]]]
    calendar: Callable[[datetime], list[dict[str, Any]]]


class Attention:
    def __init__(
        self,
        db: DatabaseManager,
        settings: Settings,
        clock: Callable[[], datetime],
        leases: JobLeases,
        backup: DailyBackup,
        parts: Parts,
        trace: TraceLog = TRACE,
    ) -> None:
        self._db, self._settings, self._clock = db, settings, clock
        self._leases, self._backup, self._parts, self._trace = leases, backup, parts, trace
        self._lock = threading.Lock()
        self._kept: tuple[float, list[dict[str, str]]] | None = None

    def facts(self) -> Facts:
        now = self._clock()
        ai = self._parts.ai()
        with self._db.read_session() as db:
            began = time.perf_counter()
            first = db.execute(select(func.min(UserRecord.created_at))).scalar()
            took = (time.perf_counter() - began) * 1000.0
            accounts = [
                (row.broker, bool(row.differences_json), row.last_synced_at or row.verified_at)
                for row in db.execute(
                    select(BrokerAccountRecord).where(BrokerAccountRecord.status == CONNECTED)
                ).scalars()
            ]
            uncertain = db.execute(
                select(func.count(OrderIntentRecord.id)).where(OrderIntentRecord.state == "uncertain")
            ).scalar_one()
            stops = db.execute(
                select(func.count(KillSwitchRecord.id)).where(KillSwitchRecord.cleared_at.is_(None))
            ).scalar_one()
            aside = db.execute(
                select(func.count(SetAsideRecord.id)).where(SetAsideRecord.found_at >= now - timedelta(days=1))
            ).scalar_one()
        return Facts(
            now=now,
            audit_valid=self._parts.audit_valid(),
            worker=self._parts.worker(),
            jobs=self._leases.status(),
            rhythm=self._parts.rhythm,
            sources=self._parts.sources(),
            set_aside_today=int(aside),
            models=[p for p in ai["providers"] if p["status"] in ("failing", "paused")],
            ai_budget_usd=float(ai["budget_usd"]),
            ai_spent_usd=float(ai["spent_today_usd"]),
            agent_queues=self._parts.agent_queues(),
            agent_runs=self._trace.share_failed("agent", _LOOK_BACK),
            accounts=accounts,
            uncertain_orders=int(uncertain),
            stops=int(stops),
            machine=resources(self._settings),
            database_ms=took,
            backup_is_on=self._backup.is_possible,
            newest_backup=self._backup.newest(),
            first_account_at=first,
            news=self._parts.news(),
            calendar=self._parts.calendar(now),
        )

    def look(self, *, max_age_seconds: float = _KEPT_SECONDS) -> list[dict[str, str]]:
        """The findings of now, or of a few seconds ago, because every open page asks for them."""
        with self._lock:
            if self._kept is not None and time.monotonic() - self._kept[0] < max_age_seconds:
                return self._kept[1]
            found = findings(self.facts())
            self._kept = (time.monotonic(), found)
            return found

    def tell(self) -> str:
        """Notify every administrator of what they have to act on. The same finding comes once a day at most."""
        serious = [f for f in self.look(max_age_seconds=0.0) if f["level"] == ACT]
        if not serious:
            return "nothing serious"
        since, sent = self._clock() - timedelta(days=1), 0
        with self._db.session() as db:
            people = [
                u.id
                for u in db.execute(select(UserRecord).where(UserRecord.is_active.is_(True))).scalars()
                if ADMIN in role_scopes(u.role)
            ]
            for finding in serious:
                known = set(
                    db.execute(
                        select(NotificationRecord.user_id).where(
                            NotificationRecord.category == _CATEGORY,
                            NotificationRecord.title == finding["title"],
                            NotificationRecord.created_at >= since,
                        )
                    ).scalars()
                )
                for user_id in people:
                    if user_id not in known:
                        notify(db, user_id, "alert", _CATEGORY, finding["title"],
                               f"{finding['detail']} {finding['action']}")  # fmt: skip
                        sent += 1
        return f"{len(serious)} serious findings, {sent} notifications sent"
