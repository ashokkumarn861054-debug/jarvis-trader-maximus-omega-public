"""Division J: independent review. These agents check the work of the others and of the application."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from pydantic import Field

from core.exceptions import ApexError, InsufficientDataError
from services.agents.framework import (
    AGENTS,
    AgentContext,
    AgentOutput,
    AgentParams,
    Division,
    Need,
    NotApplicable,
    Permission,
)
from services.agents.tools import counted, log_returns, percent
from services.markets.instruments import MarketCategory
from services.quantitative import ml
from services.quantitative.indicators import atr, rsi
from services.quantitative.volume import anchored_vwap
from services.research.strategies import TEMPLATES, get_template
from services.research.validation import audit_look_ahead, audit_strategy
from services.risk.policy import RiskPolicy

J = Division("J")


class RunParams(AgentParams):
    run_id: str | None = Field(default=None, max_length=64, description="Experiment to review; empty for the newest")


def _experiment(ctx: AgentContext, params: RunParams) -> dict[str, Any]:
    run_id = params.run_id
    if run_id is None:
        rows = [r for r in ctx.experiments() if r["kind"] == "strategy"]
        if not rows:
            raise NotApplicable("There is no saved strategy test yet. Run one in the strategy lab first.")
        run_id = str(rows[0]["run_id"])
    found = ctx.experiment(run_id)
    if found.get("kind") != "strategy":
        raise NotApplicable("This review is for strategy tests.")
    return found


@J.agent(
    "strategy_review",
    "Strategy review",
    purpose="Gives a second opinion on a saved strategy test before anyone relies on it.",
    method="Reads the stored checks and applies stricter bars for trade count, drawdown, and luck",
    needs=(Need.EXPERIMENTS,),
    params=RunParams,
    outputs={
        "run_id": "Experiment reviewed",
        "strategy": "Strategy",
        "decision": "reject, not proven, or usable on paper",
        "reasons": "Why",
        "unseen_return_pct": "Return on data not used for tuning",
        "unseen_trades": "Trades on that data",
    },
    limits=("A test that passes here can still fail tomorrow.",),
)
def strategy_review(ctx: AgentContext, params: RunParams) -> AgentOutput:
    e = _experiment(ctx, params)
    unseen = e["out_of_sample"]
    reasons = [c["detail"] for c in e["checks"] if c["passed"] is False]
    if unseen["total_trades"] < 30:
        reasons.append(f"Only {unseen['total_trades']} trades on unseen data; 30 are a fair minimum.")
    if unseen.get("max_drawdown_pct") is not None and abs(unseen["max_drawdown_pct"]) > 25:
        reasons.append(f"It once lost {abs(unseen['max_drawdown_pct']):.0f}% from a peak.")
    evidence = e["verdict"]["evidence"]
    if evidence == "none" or not e["is_real_data"]:
        decision = "reject"
    elif reasons:
        decision = "not proven"
    else:
        decision = "usable on paper"
    return AgentOutput(
        f"{e['strategy']} on {e['instrument']}: {decision}."
        + (f" Main reason: {reasons[0]}" if reasons else " It passed every check, which justifies paper trading only."),
        {
            "run_id": e["run_id"], "strategy": e["strategy"], "decision": decision, "reasons": reasons,
            "unseen_return_pct": unseen["return_pct"], "unseen_trades": unseen["total_trades"],
        },
    )  # fmt: skip


@J.agent(
    "backtest_integrity",
    "Back-test integrity",
    purpose="Checks that a stored back-test can be repeated and was done the honest way.",
    method="Runs the test again and compares every number; checks costs, unseen data, real prices, and look-ahead",
    needs=(Need.EXPERIMENTS,),
    params=RunParams,
    heavy=True,
    timeout=90.0,
    outputs={
        "repeatable": "Whether running it again gave the same numbers",
        "differences": "Why it did not, when it did not",
        "checks": "Each integrity check and whether it passed",
        "passed": "Whether all of them passed",
    },
    limits=("A source that revises its history makes an old test differ without any fault.",),
)
def backtest_integrity(ctx: AgentContext, params: RunParams) -> AgentOutput:
    e = _experiment(ctx, params)
    again = ctx.repeat_experiment(e["run_id"])
    disclosure = e.get("disclosure", {})
    checks = [
        {"check": "repeatable", "passed": bool(again["same_result"])},
        {"check": "real_prices", "passed": bool(e["is_real_data"])},
        {"check": "costs_included", "passed": bool(disclosure.get("costs"))},
        {"check": "unseen_data_kept", "passed": bool(e.get("split_at"))},
        {"check": "no_look_ahead", "passed": bool(e.get("look_ahead", {}).get("passed"))},
        {"check": "fills_after_signals", "passed": "next bar's open" in str(disclosure.get("execution_model", ""))},
    ]
    failed = [str(c["check"]).replace("_", " ") for c in checks if not c["passed"]]
    return AgentOutput(
        "The stored test can be repeated and passed every integrity check."
        if not failed
        else f"The stored test failed: {', '.join(failed)}.",
        {
            "repeatable": bool(again["same_result"]), "differences": again.get("reasons", []), "checks": checks,
            "passed": not failed,
        },
        warnings=["Do not rely on this test until the failed checks are explained."] if failed else [],
    )  # fmt: skip


class HorizonParams(AgentParams):
    bars_ahead: int = Field(default=5, ge=1, le=30, description="How far ahead the labels look")


@J.agent(
    "data_leakage_detection",
    "Data leakage",
    purpose="Proves that the model pipeline cannot see the future.",
    method="Trains on shuffled outcomes, which must give no skill; checks the gap between train and test and features",
    needs=(Need.BARS,),
    params=HorizonParams,
    minimum_bars=600,
    heavy=True,
    timeout=60.0,
    outputs={
        "skill_on_shuffled": "Area under the curve on shuffled outcomes; 0.5 means none",
        "leak_suspected": "Whether the pipeline found skill where there cannot be any",
        "gap_bars": "Bars left out between training and testing",
        "features_look_ahead_free": "Whether features stay the same when later bars are removed",
    },
    limits=("Catches leaks in the pipeline, not ones built into the source's data.",),
)
def data_leakage_detection(ctx: AgentContext, params: HorizonParams) -> AgentOutput:
    s = ctx.bars(1500)
    features = ml.build_features(s)
    data = ml.make_dataset(s, ml.forward_labels(s, params.bars_ahead), features)
    mixed = ml.Dataset(data.features, np.random.default_rng(11).permutation(data.outcomes), data.returns, data.horizon)
    ctx.check()
    result = ml.walk_forward(mixed, ml.model_trainer("logistic"))
    score = float(ml.score(result, data.horizon)["auc"] or 0.5)

    def table(series: Any) -> dict[str, np.ndarray]:
        built = ml.build_features(series)
        out = np.full((len(series), len(built.names)), np.nan)
        out[built.bars] = built.values
        return {name: out[:, i] for i, name in enumerate(built.names)}

    ctx.check()
    clean = audit_look_ahead(table, s, cuts=4, earliest=150)["passed"]
    # With shuffled outcomes the score should stay near one half. Allow for chance in a sample of this size.
    slack = 3 * math.sqrt(1.0 / (3.0 * max(1, len(result.outcomes) // data.horizon)))
    leak = abs(score - 0.5) > slack or not clean
    return AgentOutput(
        f"No leak found: on shuffled outcomes the model scored {score:.3f}, where 0.5 is no skill."
        if not leak
        else f"A leak is suspected: the score on shuffled outcomes was {score:.3f}.",
        {
            "skill_on_shuffled": score, "leak_suspected": leak, "gap_bars": data.horizon,
            "features_look_ahead_free": clean,
        },
        warnings=["Do not trust model results until this is fixed."] if leak else [],
    )  # fmt: skip


@J.agent(
    "overfitting_detection",
    "Overfitting",
    purpose="Judges whether a tuned strategy learned noise.",
    method="Number of settings tried, chance of overfitting, chance of skill after many tries, and the drop unseen",
    needs=(Need.EXPERIMENTS,),
    params=RunParams,
    outputs={
        "settings_tried": "Number of settings compared",
        "overfitting_chance": "Chance that the best setting was just lucky",
        "skill_chance": "Chance of real skill after counting every try",
        "tuned_sharpe": "Return for risk on the data used for tuning",
        "unseen_sharpe": "The same on unseen data",
        "overfitted": "Whether the evidence points to overfitting",
    },
    limits=("Low numbers do not prove an edge; they only fail to show that it was luck.",),
)
def overfitting_detection(ctx: AgentContext, params: RunParams) -> AgentOutput:
    e = _experiment(ctx, params)
    luck = e["luck"]
    tuning = luck.get("tuning") or {}
    chance = (luck.get("overfitting") or {}).get("probability_of_overfitting")
    skill = tuning.get("probability_of_skill")
    tuned, unseen = e["in_sample"]["sharpe_ratio"], e["out_of_sample"]["sharpe_ratio"]
    signs = []
    if chance is not None and chance >= 0.5:
        signs.append(f"the chance that tuning picked noise is {percent(chance, 0)}")
    if skill is not None and skill < 0.9:
        signs.append(f"after {tuning.get('settings_tried')} tries the chance of skill is only {percent(skill, 0)}")
    if tuned > 0.5 and unseen < tuned / 2:
        signs.append("the result on unseen data is less than half of the tuned one")
    if not e.get("tuned"):
        signs = [s for s in signs if "unseen" in s]
    return AgentOutput(
        f"Signs of overfitting: {'; '.join(signs)}." if signs else "No clear sign of overfitting.",
        {
            "settings_tried": tuning.get("settings_tried", 1), "overfitting_chance": chance, "skill_chance": skill,
            "tuned_sharpe": tuned, "unseen_sharpe": unseen, "overfitted": bool(signs),
        },
    )  # fmt: skip


_SURVIVAL = {
    MarketCategory.INDIAN_EQUITIES: ("medium", "Companies that failed or left the index are missing from a list of "
                                     "shares chosen today."),
    MarketCategory.GLOBAL_EQUITIES: ("medium", "Delisted companies are missing from a list of shares chosen today."),
    MarketCategory.INTERNATIONAL_EQUITIES: ("medium", "Delisted companies are missing from a list chosen today."),
    MarketCategory.CRYPTOCURRENCIES: ("high", "Most coins that ever traded have died; today's list holds survivors."),
    MarketCategory.INDICES: ("low", "An index's level already includes the companies it has dropped."),
    MarketCategory.FOREIGN_EXCHANGE: ("low", "Major currencies have long continuous histories."),
}  # fmt: skip


@J.agent(
    "survivorship_bias",
    "Survivorship bias",
    purpose="Warns when results rest on instruments that are only here because they survived.",
    method="Judges the market's kind, the length of history, and how many instruments were tried before reporting one",
    needs=(Need.BARS, Need.EXPERIMENTS),
    minimum_bars=30,
    outputs={
        "risk": "low, medium, or high",
        "why": "Reason",
        "history_from": "First date of the price history",
        "instruments_tested": "Instruments you have tested strategies on",
        "share_with_evidence": "Share of those tests that found some evidence",
        "selection_warning": "Whether picking the good results out of many tries is a danger",
    },
    limits=("Delisted instruments are not available from the free sources, so this can warn but not correct.",),
)
def survivorship_bias(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.daily(2000, minimum=30)
    risk, why = _SURVIVAL.get(ctx.instrument.category, ("medium", "The list of instruments was chosen today."))
    rows = [r for r in ctx.experiments() if r["kind"] == "strategy"]
    tested = sorted({r["instrument"] for r in rows})
    with_evidence = sum(r.get("evidence") in ("some", "weak") for r in rows)
    picking = len(rows) >= 10 and with_evidence > 0
    return AgentOutput(
        f"Survivorship risk is {risk}: {why}"
        + (f" You have run {counted(len(rows), 'test')}, so do not report only the best." if picking else ""),
        {
            "risk": risk, "why": why, "history_from": s.candles[0].timestamp.date().isoformat(),
            "instruments_tested": len(tested), "share_with_evidence": with_evidence / len(rows) if rows else None,
            "selection_warning": picking,
        },
    )  # fmt: skip


@J.agent(
    "look_ahead_bias",
    "Look-ahead check",
    purpose="Proves that no built-in strategy uses prices from the future.",
    method="Recomputes every strategy's signals with later bars removed and requires the same past values",
    needs=(Need.BARS,),
    minimum_bars=400,
    heavy=True,
    timeout=90.0,
    outputs={
        "audited": "Strategies checked",
        "clean": "Strategies whose signals never changed",
        "failed": "Strategies that looked ahead",
        "skipped": "Strategies that need other bars or volume",
    },
    limits=("Checks the built-in strategies on this instrument's bars, at several cut points.",),
)
def look_ahead_bias(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars(700)
    calendar = ctx.instrument.calendar
    clean: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    for name in TEMPLATES:
        ctx.check()
        template = get_template(name)
        frames = template.timeframes
        if (
            name == "custom_rule"
            or (frames and s.timeframe not in frames)
            or (template.needs_volume and not s.has_volume)
        ):
            skipped.append(name)
            continue
        try:
            report = audit_strategy(template, template.settings(None), s, calendar)
        except ApexError:
            skipped.append(name)
            continue
        (clean if report["passed"] else failed).append(name)
    if not clean and not failed:
        raise InsufficientDataError("No strategy could be checked on these bars.")
    return AgentOutput(
        f"{len(clean)} strategies checked: none looks ahead."
        if not failed
        else f"These strategies look ahead and their results are invalid: {', '.join(failed)}.",
        {"audited": len(clean) + len(failed), "clean": clean, "failed": failed, "skipped": skipped},
        warnings=["Do not use the failed strategies."] if failed else [],
    )


_SENSIBLE = {
    "max_risk_per_trade_pct": (0.02, "Risk per trade"),
    "max_open_risk_pct": (0.06, "Open risk"),
    "max_daily_loss_pct": (0.05, "Daily loss"),
    "max_total_drawdown_pct": (0.2, "Drawdown"),
    "max_symbol_exposure_pct": (0.3, "One instrument"),
    "max_sector_exposure_pct": (0.6, "One sector"),
}


@J.agent(
    "risk_policy_review",
    "Risk policy review",
    purpose="Points out limits that are looser than common practice, before they matter.",
    method="Compares each of your limits with a conventional ceiling and with the defaults",
    needs=(Need.ACCOUNT,),
    outputs={
        "concerns": "Limits looser than common practice",
        "looser_than_default": "Limits you have loosened",
        "tighter_than_default": "Limits you have tightened",
        "verdict": "sensible, loose, or dangerous",
    },
    limits=("The ceilings are conventions, not science.",),
)
def risk_policy_review(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    limits, usual = ctx.account.limits(), RiskPolicy()
    concerns: list[dict[str, Any]] = []
    for name, (ceiling, title) in _SENSIBLE.items():
        value = float(getattr(limits, name))
        if value > ceiling * 1.0001:
            concerns.append({"limit": name, "title": title, "value": value, "common_ceiling": ceiling})
    looser = [n for n in _SENSIBLE if getattr(limits, n) > getattr(usual, n)]
    tighter = [n for n in _SENSIBLE if getattr(limits, n) < getattr(usual, n)]
    severe = any(c["value"] > 2.5 * c["common_ceiling"] for c in concerns)
    verdict = "dangerous" if severe else "loose" if concerns else "sensible"
    return AgentOutput(
        "Your limits are within common practice."
        if not concerns
        else f"Your limits are {verdict}: {concerns[0]['title'].lower()} allows {percent(concerns[0]['value'], 0)}.",
        {"concerns": concerns, "looser_than_default": looser, "tighter_than_default": tighter, "verdict": verdict},
        warnings=[f"{c['title']} is set to {percent(c['value'], 0)}." for c in concerns],
    )


@J.agent(
    "model_performance_review",
    "Model performance",
    purpose="Checks whether forecasts and AI answers have earned any trust so far.",
    method="Scores past forecasts against what happened and summarises the AI calls, costs, and failures",
    needs=(Need.FORECASTS, Need.SYSTEM),
    outputs={
        "scored_forecasts": "Forecasts whose outcome is known",
        "hit_rate": "Share of correct directions",
        "brier": "Mean squared error of the probabilities; 0.25 is a coin toss",
        "better_than_coin": "Whether that error is clearly below 0.25",
        "ai_spent_today_usd": "Spent on AI today",
        "ai_failing": "AI providers that are failing",
    },
    limits=("Few forecasts say little. Overlapping ones are not independent.",),
)
def model_performance_review(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    rows = [f for f in ctx.forecasts() if f.get("outcome_price") is not None]
    ai = ctx.system("ai")
    hit = brier = None
    better = None
    if rows:
        up = np.array([float(f["outcome_price"]) > float(f["reference_price"]) for f in rows], dtype=float)
        p = np.array([float(f["probability_up"]) for f in rows])
        hit = float(np.mean((p > 0.5) == (up > 0.5)))
        errors = (p - up) ** 2
        brier = float(errors.mean())
        if len(rows) >= 30:
            better = bool(brier + 2 * errors.std(ddof=1) / math.sqrt(len(rows)) < 0.25)
    failing = [p["title"] for p in ai.get("providers", []) if p["status"] in ("failing", "paused")]
    text = (
        f"Forecasts with outcomes: {len(rows)}. Share that pointed the right way: {percent(hit, 0)}."
        if rows
        else "No forecast has an outcome yet, so no model has earned trust."
    )
    if ai.get("mode") != "model":
        text += " No AI model is set up."
    return AgentOutput(
        text,
        {
            "scored_forecasts": len(rows), "hit_rate": hit, "brier": brier, "better_than_coin": better,
            "ai_spent_today_usd": ai.get("spent_today_usd", 0.0), "ai_failing": failing,
        },
    )  # fmt: skip


_READ_OR_PREVIEW = {
    Permission.READ_MARKET, Permission.READ_ACCOUNT, Permission.READ_RESEARCH, Permission.READ_SYSTEM,
    Permission.PREVIEW_ORDER,
}  # fmt: skip


@J.agent(
    "trading_permission_review",
    "Trading permissions",
    purpose="Checks who and what can trade: you, your API keys, the agents, and real money.",
    method="Reads your role and keys, inspects every agent's permissions, and reads the live-trading lock",
    needs=(Need.SYSTEM,),
    outputs={
        "role": "Your role",
        "paper_orders_allowed": "Whether you may place paper orders",
        "keys_that_can_trade": "API keys that may place paper orders",
        "agents_can_place_orders": "Whether any agent has a permission to trade",
        "real_money_locked": "Whether real-money trading is locked",
        "concerns": "What deserves attention",
    },
    limits=("Covers your own account and keys.",),
)
def trading_permission_review(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    user, keys, live = ctx.system("user"), ctx.system("keys"), ctx.system("live")
    trading = [k for k in keys if not k["revoked"] and "demo" in k["scopes"].split(",")]
    agents = any(set(spec.permissions) - _READ_OR_PREVIEW for spec in AGENTS.values())
    locked = not live["ready"]
    concerns = []
    if any(k["expires_at"] is None for k in trading):
        concerns.append("An API key that can trade never expires.")
    if agents:
        concerns.append("An agent has a permission it should not have.")
    if not locked:
        concerns.append("Real-money orders are open in at least one account. Each still needs your confirmation.")
    return AgentOutput(
        f"You can {'' if 'demo' in user['scopes'] else 'not '}place paper orders. Keys of yours that can: "
        f"{len(trading)}. {'An agent can' if agents else 'No agent can'}, and real money is "
        f"{'locked' if locked else 'NOT locked'}.",
        {
            "role": user["role"], "paper_orders_allowed": "demo" in user["scopes"],
            "keys_that_can_trade": [{"name": k["name"], "expires_at": k["expires_at"]} for k in trading],
            "agents_can_place_orders": agents, "real_money_locked": locked, "concerns": concerns,
        },
        warnings=concerns,
    )  # fmt: skip


def _plain_rsi(closes: np.ndarray, period: int = 14) -> float:
    changes = [float(b - a) for a, b in zip(closes[:-1], closes[1:], strict=True)]
    up = sum(max(c, 0.0) for c in changes[:period]) / period
    down = sum(max(-c, 0.0) for c in changes[:period]) / period
    for c in changes[period:]:
        up = (up * (period - 1) + max(c, 0.0)) / period
        down = (down * (period - 1) + max(-c, 0.0)) / period
    return 50.0 if up + down == 0 else 100.0 * up / (up + down)


def _plain_atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> float:
    ranges = [float(highs[0] - lows[0])]
    for i in range(1, len(closes)):
        ranges.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
    value = sum(ranges[:period]) / period
    for r in ranges[period:]:
        value = (value * (period - 1) + r) / period
    return float(value)


@J.agent(
    "independent_verification",
    "Independent verification",
    purpose="Recomputes key numbers with separate, plain code and compares them with what the application says.",
    method="RSI, average true range, volatility, VWAP, and the ledger balance, each computed a second way",
    needs=(Need.BARS, Need.ACCOUNT),
    minimum_bars=100,
    outputs={
        "checks": "Each number: the application's value, the recomputed one, and whether they agree",
        "all_agree": "Whether every pair agrees",
    },
    limits=("Agreement shows the arithmetic is right, not that the inputs are.",),
)
def independent_verification(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars(300)
    closes = s.closes
    pairs: list[tuple[str, float, float]] = [
        ("RSI (14)", float(rsi(closes)[-1]), _plain_rsi(closes)),
        ("Average true range (14)", float(atr(s.highs, s.lows, closes)[-1]), _plain_atr(s.highs, s.lows, closes)),
    ]
    returns = log_returns(s)
    mean = math.fsum(returns) / len(returns)
    plain = math.sqrt(math.fsum((float(r) - mean) ** 2 for r in returns) / (len(returns) - 1))
    pairs.append(("Volatility per bar", float(np.std(returns, ddof=1)), plain))
    if s.has_volume and s.volumes[-60:].sum() > 0:
        rows = s.candles[-60:]
        total = math.fsum((c.high + c.low + c.close) / 3 * c.volume for c in rows)
        pairs.append(("VWAP over 60 bars", float(anchored_vwap(s, len(s) - 60).vwap[-1]), total / math.fsum(
            c.volume for c in rows)))  # fmt: skip
    view = ctx.account.portfolio()
    entries = ctx.account.ledger()
    if entries and view.get("balance") is not None:
        epoch = max(int(e["epoch"]) for e in entries)
        current = [e for e in entries if int(e["epoch"]) == epoch]
        if any(e["kind"] == "opening_balance" for e in current):
            pairs.append(("Account balance", float(view["balance"]), math.fsum(float(e["amount"]) for e in current)))
    checks = [
        {"name": n, "application": a, "recomputed": b, "agrees": math.isclose(a, b, rel_tol=1e-6, abs_tol=0.01)}
        for n, a, b in pairs
    ]
    wrong = [str(c["name"]) for c in checks if not c["agrees"]]
    return AgentOutput(
        f"All {len(checks)} recomputed numbers agree." if not wrong else f"These do not agree: {', '.join(wrong)}.",
        {"checks": checks, "all_agree": not wrong},
        warnings=["Report this: the application computes something wrong."] if wrong else [],
    )
