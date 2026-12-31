"""Division I: running the application. These agents observe and advise. They change nothing themselves."""

from __future__ import annotations

import math
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from pydantic import Field

from services.agents.framework import AGENTS, AgentContext, AgentOutput, AgentParams, Division, Need
from services.agents.planner import agents_for, classify, task
from services.agents.tools import counted, log_returns, percent
from services.markets.calendars import target_holidays
from services.markets.instruments import get_instrument
from services.markets.names import instrument_in

I = Division("I")  # noqa: E741 - the catalogue names its divisions A to J
_SYSTEM = (Need.SYSTEM,)


class QuestionParams(AgentParams):
    question: str = Field(default="Analyze this market", max_length=2000, description="What you want to know")


@I.agent(
    "task_planning",
    "Task planning",
    purpose="Turns a question into a plan: what kind of task it is and which agents should work on it.",
    method="Fixed word rules pick the kind of task; each kind has its own list of agents",
    needs=(),
    params=QuestionParams,
    outputs={
        "task": "Kind of task",
        "instrument": "Instrument named in the question or chosen",
        "agents": "Agents that would work on it, in order",
        "needs_instrument": "Whether an instrument must be chosen first",
    },
    limits=("Recognizes English words only. The AI planner, when a model is set up, understands more.",),
)
def task_planning(ctx: AgentContext, params: QuestionParams) -> AgentOutput:
    instrument = instrument_in(params.question) or (ctx.instrument.symbol if ctx.has_instrument else None)
    kind = task(classify(params.question, instrument))
    agents = agents_for(kind.id, instrument)
    missing = kind.needs_instrument and instrument is None
    return AgentOutput(
        f"This is a task to {kind.title.lower()}; {counted(len(agents), 'agent')} would work on it"
        + (", once you choose an instrument." if missing else "."),
        {"task": kind.id, "instrument": instrument, "agents": agents, "needs_instrument": missing},
    )


@I.agent(
    "agent_orchestration",
    "Agent orchestration",
    purpose="Reports how the agents themselves are doing: which fail, which are slow.",
    method="Summarises your recent agent runs by status and duration",
    needs=_SYSTEM,
    outputs={
        "runs": "Recent runs counted",
        "by_status": "Runs by outcome",
        "slowest": "The five slowest runs",
        "failing": "Agents that failed or timed out, with counts",
        "registered": "Number of agents in the catalog",
    },
    limits=("Covers your own most recent 500 runs.",),
)
def agent_orchestration(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    runs = ctx.system("agent_runs")
    status = Counter(str(r["status"]) for r in runs)
    failing = Counter(str(r["agent_id"]) for r in runs if r["status"] in ("failed", "timeout"))
    slow = sorted(runs, key=lambda r: -float(r["duration_ms"]))[:5]
    return AgentOutput(
        f"{counted(len(runs), 'recent agent run')}: {status.get('ok', 0)} succeeded and {sum(failing.values())} "
        "failed or ran out of time."
        if runs
        else f"No agent has run yet. {len(AGENTS)} are available.",
        {
            "runs": len(runs), "by_status": dict(status),
            "slowest": [{"agent_id": r["agent_id"], "duration_ms": r["duration_ms"]} for r in slow],
            "failing": dict(failing.most_common(10)), "registered": len(AGENTS),
        },
        warnings=[f"Failing most: {failing.most_common(1)[0][0]}."] if failing else [],
    )  # fmt: skip


class QualityParams(AgentParams):
    jump: float = Field(default=8.0, ge=3, le=30, description="Moves beyond this many usual daily moves are flagged")


@I.agent(
    "data_quality_monitoring",
    "Data quality",
    purpose="Looks for gaps, stale bars, strange jumps, and missed share splits in the price history.",
    method="Compares bar dates with the exchange calendar and returns with their usual size",
    needs=(Need.BARS,),
    params=QualityParams,
    minimum_bars=30,
    outputs={
        "bars": "Bars checked",
        "missing_days": "Trading days without a bar",
        "stale": "Whether the newest bar is older than the last finished session",
        "zero_volume": "Bars without volume",
        "outliers": "Unusually large moves",
        "suspected_splits": "Moves that look like an unadjusted share split",
        "quality": "good, check, or poor",
    },
    limits=("An exchange holiday that the calendar does not know looks like a missing day.",),
)
def data_quality_monitoring(ctx: AgentContext, params: QualityParams) -> AgentOutput:
    s = ctx.daily(500, minimum=30)
    calendar = get_instrument(s.symbol).calendar
    # Daily bars carry their trading date at midnight UTC. In New York time that would be the day before.
    dates = [c.timestamp.date() for c in s.candles]
    have = set(dates)
    closed = {
        day for year in range(dates[0].year, ctx.now.year + 1) for day in target_holidays(year) if s.source == "ecb"
    }
    # In a year without a holiday table, a holiday cannot be told from a missing day, so that year is not judged.
    # Currencies have no such table because they trade on holidays.
    expected = [
        x.day for x in calendar.sessions_between(dates[0], dates[-1])
        if x.day not in closed and (calendar.kind == "fx" or calendar.holidays_known(x.day))
    ]  # fmt: skip
    missing = [d.isoformat() for d in expected if d not in have]
    previous = None
    for back in range(1, 15):
        session = calendar.session((ctx.now - timedelta(days=back)).date())
        if session is not None and session.day not in closed:
            previous = session.day
            break
    stale = previous is not None and dates[-1] < previous
    r = log_returns(s)
    usual = float(np.median(np.abs(r - np.median(r))) * 1.4826) or float(r.std()) or 1e-9
    big = [i for i in range(len(r)) if abs(r[i]) > params.jump * usual]
    splits = []
    for i in big:
        ratio = float(s.closes[i + 1] / s.closes[i])
        for factor in (2, 3, 4, 5, 10):
            if abs(ratio * factor - 1) < 0.04 or abs(ratio / factor - 1) < 0.04:
                splits.append({"date": dates[i + 1].isoformat(), "ratio": round(ratio, 4)})
                break
    zero = int(np.sum(s.volumes <= 0)) if s.has_volume else 0
    share = len(missing) / max(1, len(expected))
    quality = "poor" if splits or share > 0.05 else "check" if missing or stale or big or zero else "good"
    problems = []
    if missing:
        problems.append(counted(len(missing), "trading day is missing", "trading days are missing"))
    if stale:
        problems.append("the newest bar is old")
    if splits:
        problems.append(counted(len(splits), "move looks like a share split", "moves look like share splits"))
    elif big:
        problems.append(counted(len(big), "move is unusually large", "moves are unusually large"))
    if zero:
        problems.append(counted(zero, "bar has no volume", "bars have no volume"))
    listed = " and ".join(filter(None, [", ".join(problems[:-1]), *problems[-1:]]))
    return AgentOutput(
        f"{s.symbol}: {len(s)} daily bars"
        + {"good": " of good quality.", "check": f". Worth a look: {listed}.", "poor": f" of poor quality: {listed}."}[
            quality
        ],
        {
            "bars": len(s), "missing_days": missing[-20:], "stale": stale, "zero_volume": zero,
            "outliers": [{"date": dates[i + 1].isoformat(), "move": math.expm1(float(r[i]))} for i in big[-20:]],
            "suspected_splits": splits, "quality": quality,
        },
        warnings=["Results based on this history may be wrong."] if quality == "poor" else [],
    )  # fmt: skip


def _failures(ctx: AgentContext) -> list[dict[str, Any]]:
    """Everything that is visibly not working, the most serious first. Shared with the recovery agent."""
    found: list[dict[str, Any]] = []
    health = ctx.system("health")
    if health["database"] != "ok":
        found.append({"part": "database", "problem": "The database does not answer.", "severity": 3})
    if health["audit_chain_valid"] is False:
        found.append({"part": "audit", "problem": "The audit log failed its integrity check.", "severity": 3})
    if health["worker"] == "stopped":
        found.append({"part": "worker", "problem": "The background worker is not running.", "severity": 2})
    for job in ctx.system("jobs"):
        if job["last_status"] == "failed":
            found.append(
                {"part": f"job:{job['name']}", "problem": f"The last run failed: {job['last_detail']}", "severity": 2}
            )
    for source in ctx.system("providers"):
        if source["status"] in ("failing", "paused"):
            found.append(
                {
                    "part": f"source:{source['id']}",
                    "problem": f"{source['title']} is {source['status']}: {source.get('detail') or 'no detail'}",
                    "severity": 1,
                }
            )  # fmt: skip
    for provider in ctx.system("ai").get("providers", []):
        if provider["status"] in ("failing", "paused"):
            found.append({"part": f"ai:{provider['id']}", "problem": f"{provider['title']} is failing.", "severity": 1})
    return sorted(found, key=lambda f: -int(f["severity"]))


@I.agent(
    "failure_detection",
    "Failure detection",
    purpose="Lists everything that is visibly failing right now.",
    method="Checks the database, audit log, worker, scheduled jobs, data sources, and AI providers",
    needs=_SYSTEM,
    outputs={
        "failures": "Each failing part, what is wrong, and how serious it is",
        "count": "Number of failures",
        "most_urgent": "The most serious one",
    },
    limits=("Sees only what has been tried: an unused source can be broken without showing it.",),
)
def failure_detection(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    found = _failures(ctx)
    return AgentOutput(
        f"Failing parts: {len(found)}. Most urgent: {found[0]['problem']}" if found else "Nothing is failing.",
        {"failures": found, "count": len(found), "most_urgent": found[0] if found else None},
    )


_REMEDIES = {
    "database": ("Check that the database file or server is reachable and that the disk is not full.", False),
    "audit": ("Stop trading, restore the database from a backup, and find out who changed it.", False),
    "worker": ("Restart the application, or start the worker with: python -m apps.worker.main", False),
    "job": ("It runs again at its next turn. If it keeps failing, read the log for its name.", True),
    "source": ("Wait: a paused source is tried again after its cool-off. Check your key and the network.", True),
    "ai": ("Another provider or fixed rules are used meanwhile. Check the key and your budget.", True),
}


@I.agent(
    "recovery_coordination",
    "Recovery steps",
    purpose="Says what to do about each failure, and which ones the application repairs by itself.",
    method="Matches every detected failure with its remedy, the most serious first",
    needs=_SYSTEM,
    outputs={
        "steps": "For each failure: what to do and whether it repairs itself",
        "needs_you": "Number of failures that do not repair themselves",
    },
    limits=("Gives advice only. It restarts and changes nothing.",),
)
def recovery_coordination(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    steps = []
    for item in _failures(ctx):
        action, automatic = _REMEDIES[str(item["part"]).split(":")[0]]
        steps.append({"part": item["part"], "problem": item["problem"], "action": action, "automatic": automatic})
    mine = sum(not s["automatic"] for s in steps)
    return AgentOutput(
        f"Problems that need you: {mine}. Problems that repair themselves: {len(steps) - mine}. First step: "
        f"{steps[0]['action']}"
        if steps
        else "No recovery is needed.",
        {"steps": steps, "needs_you": mine},
    )


@I.agent(
    "configuration_validation",
    "Configuration check",
    purpose="Finds settings that are unsafe or that do not work together. It never shows any secret.",
    method="Rules over the non-secret settings: keys, sign-up, origins, worker, database, live trading",
    needs=_SYSTEM,
    outputs={
        "problems": "Settings that should be changed",
        "notes": "Settings worth knowing about",
        "checked": "Number of rules applied",
    },
    limits=("Checks the settings of this process only, not of a server in front of it.",),
)
def configuration_validation(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    c = ctx.system("settings")
    production = c["env"] == "production"
    rules: list[tuple[bool, str, str]] = [
        (not c["secret_key_from_environment"], "note", "The sign-in key is kept in the data folder; back it up."),
        (not c["encryption_key_from_environment"], "note",
         "The storage key is kept in the data folder; without it stored images cannot be read."),
        ("*" in c["cors_origins"], "problem", "Every website may call this server (CORS is *)."),
        (c["live_trading_enabled"], "note",
         "The operator allows real-money trading. Each account still needs its owner's own permission."),
        (c["live_trading_enabled"] and c["registration_open"], "problem",
         "Real-money trading is allowed while anyone who can reach the server can register. Close registration."),
        (production and c["registration_open"], "note", "Anyone who can reach the server can register."),
        (not c["worker_enabled"], "note", "The worker is off here; run it as its own process."),
        (c["database_is_sqlite"] and production, "note", "SQLite suits one server. Use PostgreSQL for more."),
        (not c["ai_keys"], "note", "No AI provider key is set, so answers use fixed rules."),
        (c["private_data_use"], "note", "A data source for private use only is switched on; do not add other users."),
    ]  # fmt: skip
    problems = [text for found, kind, text in rules if found and kind == "problem"]
    notes = [text for found, kind, text in rules if found and kind == "note"]
    return AgentOutput(
        f"Settings that need attention: {len(problems)}. {problems[0]}" if problems else "No unsafe setting was found.",
        {"problems": problems, "notes": notes, "checked": len(rules)},
        warnings=problems,
    )


@I.agent(
    "audit_monitoring",
    "Audit monitoring",
    purpose="Checks that the audit log is intact and points out unusual events.",
    method="Result of the last chain verification plus counts of failed sign-ins, refused orders, and changes",
    needs=_SYSTEM,
    outputs={
        "chain_intact": "Whether the last verification found the log unchanged",
        "events": "Your recent events counted by kind",
        "failed_logins": "Failed sign-ins in the last day",
        "refused_orders": "Orders refused in the last day",
        "sensitive_changes": "Recent changes to limits, keys, passwords, or roles",
    },
    limits=("Shows your own events only.",),
)
def audit_monitoring(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    audit, events = ctx.system("audit"), ctx.system("audit_events")
    since = ctx.now - timedelta(days=1)
    recent = [e for e in events if datetime.fromisoformat(e["created_at"]) >= since]
    failed = sum(e["event_type"] == "USER_LOGIN_FAILED" for e in recent)
    refused = sum(e["event_type"] == "PAPER_ORDER_REJECTED" for e in recent)
    sensitive = [
        {"event": e["event_type"], "time": e["created_at"]}
        for e in events
        if e["event_type"]
        in ("RISK_LIMITS_CHANGED", "API_KEY_CREATED", "USER_PASSWORD_CHANGED", "USER_PASSWORD_RESET", "USER_UPDATED")
    ][:10]
    intact = audit["valid"]
    state = "intact" if intact else "BROKEN" if intact is False else "not yet checked"
    warnings = []
    if intact is False:
        warnings.append("The audit log was altered. Treat the data as untrusted.")
    if failed >= 5:
        warnings.append(f"{counted(failed, 'failed sign-in')} in a day could be someone guessing your password.")
    return AgentOutput(
        f"The audit log is {state}. In the last day: {counted(failed, 'failed sign-in')} and "
        f"{counted(refused, 'refused order')}.",
        {
            "chain_intact": intact, "events": dict(Counter(e["event_type"] for e in events)), "failed_logins": failed,
            "refused_orders": refused, "sensitive_changes": sensitive,
        },
        warnings=warnings,
    )  # fmt: skip


@I.agent(
    "resource_monitoring",
    "Resources",
    purpose="Watches processor load, memory, disk space, and database size before they run out.",
    method="Reads the operating system's figures and compares them with fixed thresholds",
    needs=_SYSTEM,
    outputs={
        "load_per_cpu": "Processor load per core",
        "memory_used": "Share of memory in use",
        "disk_free": "Share of disk space free",
        "database_mb": "Size of the database in megabytes, when it is a file",
        "threads": "Threads of this process",
        "tight": "Resources that are running short",
    },
    limits=("Describes this machine at this moment.",),
)
def resource_monitoring(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    r = ctx.system("resources")
    load = r["load_1m"] / max(1, r["cpu_count"]) if r.get("load_1m") is not None else None
    total, available = r.get("memory_total_bytes"), r.get("memory_available_bytes")
    used = 1 - available / total if total and available is not None else None
    free = r["disk_free_bytes"] / r["disk_total_bytes"] if r.get("disk_total_bytes") else None
    size = r["database_bytes"] / 1e6 if r.get("database_bytes") is not None else None
    tight = []
    if load is not None and load > 1.5:
        tight.append("processor")
    if used is not None and used > 0.9:
        tight.append("memory")
    if free is not None and free < 0.1:
        tight.append("disk")
    return AgentOutput(
        f"Running short of {', '.join(tight)}."
        if tight
        else f"Resources are fine: memory {percent(used, 0)} used, disk {percent(free, 0)} free.",
        {
            "load_per_cpu": load, "memory_used": used, "disk_free": free, "database_mb": size,
            "threads": r.get("threads"), "tight": tight,
        },
        warnings=[f"Free some {t} before it stops the application." for t in tight],
    )  # fmt: skip


@I.agent(
    "notification_management",
    "Notifications",
    purpose="Sorts your notifications and alert rules so that important ones are not buried.",
    method="Counts unread ones by severity and finds rules that keep failing",
    needs=_SYSTEM,
    outputs={
        "unread": "Unread notifications",
        "by_severity": "Unread ones by severity",
        "noisiest": "Kind that sends the most",
        "failing_rules": "Alert rules that cannot be checked",
        "active_rules": "Alert rules that are watching",
    },
    limits=("Notifications are shown inside the application only.",),
)
def notification_management(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    notes, rules = ctx.system("notifications"), ctx.system("rules")
    unread = [n for n in notes if not n["is_read"]]
    noisy = Counter(str(n["category"]) for n in notes).most_common(1)
    failing = [
        {"instrument": r["instrument"], "condition": r["condition_type"], "error": r["last_error"]}
        for r in rules
        if r["is_active"] and r["last_error"]
    ]
    critical = sum(str(n["severity"]).lower() in ("critical", "error") for n in unread)
    return AgentOutput(
        counted(len(unread), "unread notification") + (f", {critical} of them serious." if critical else "."),
        {
            "unread": len(unread), "by_severity": dict(Counter(str(n["severity"]).lower() for n in unread)),
            "noisiest": noisy[0][0] if noisy else None, "failing_rules": failing,
            "active_rules": sum(bool(r["is_active"]) for r in rules),
        },
        warnings=[f"Alert rules that cannot be checked, and so will not warn you: {len(failing)}."] if failing else [],
    )  # fmt: skip


@I.agent(
    "system_health",
    "System health",
    purpose="Gives one answer to the question: is the application working?",
    method="Database, audit log, worker, data sources, and request errors",
    needs=_SYSTEM,
    outputs={
        "status": "ok or degraded",
        "database": "Database state",
        "audit_intact": "Result of the last audit check",
        "worker": "State of the background worker",
        "working_sources": "Data sources that answered recently",
        "error_share": "Share of requests that ended in a server error",
        "version": "Application version",
    },
    limits=("Health of this server process only.",),
)
def system_health(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    health, metrics = ctx.system("health"), ctx.system("metrics")
    working = [p["id"] for p in ctx.system("providers") if p["status"] in ("connected", "idle")]
    requests = float(metrics.get("http_requests") or 0)
    errors = float(metrics.get("http_server_errors") or 0)
    share = errors / requests if requests else None
    status = "ok" if health["status"] == "ok" and (share or 0) < 0.02 else "degraded"
    return AgentOutput(
        f"The application is {'working normally' if status == 'ok' else 'degraded'}. Data sources that answered "
        f"recently: {len(working)}.",
        {
            "status": status, "database": health["database"], "audit_intact": health["audit_chain_valid"],
            "worker": health["worker"], "working_sources": working, "error_share": share, "version": health["version"],
        },
        warnings=[] if working else ["No data source has answered yet."],
    )  # fmt: skip
