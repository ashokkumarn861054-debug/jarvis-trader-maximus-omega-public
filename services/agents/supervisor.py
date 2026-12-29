"""The supervisor: understands a question, plans the work, runs agents, checks the answer, and stops there.

It never places an order. When the evidence points one way it may describe a paper order and what the risk layer
says about it, for the person to place or not. A language model, when one is set up, may plan and write the answer,
but its plan can only name existing agents and its text is shown only if every number in it comes from the
evidence.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections import Counter
from dataclasses import replace
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.contracts.vocabulary import Timeframe
from core.exceptions import InvalidRequestError, JarvisError, ProviderUnavailableError
from core.money import plain
from infrastructure.database.models import AnalysisRecord
from services.agents.framework import AGENTS, AgentRequest, AgentResult, AgentStatus
from services.agents.planner import TASKS, agents_for, classify, horizon, side_in, task
from services.agents.platform import Caller, PlatformData
from services.agents.runner import AgentRunner
from services.agents.tools import counted, number
from services.ai_gateway.contracts import AIRequest, AITask
from services.ai_gateway.gateway import AIGateway
from services.ai_gateway.verification import problems_in
from services.markets.instruments import Instrument, get_instrument
from services.markets.names import instruments_in, quantity_in
from services.quantitative.portfolio import round_down

log = logging.getLogger(__name__)

DISCLAIMER = (
    "This is research output, not financial advice. No one can predict prices reliably. Nothing is traded unless you "
    "place a paper order yourself; real-money trading is off."
)
MAX_AGENTS = 25
_WHICH = (
    "Which instrument do you mean? Use its name or symbol, such as Bitcoin, Nifty, or RELIANCE.NS. For any other share "
    "on the NSE, add .NS to its symbol. You can also ask about your paper account or about the system."
)

#: Results that answer whether anything has predicted this instrument's next move better than chance. Most opinions
#: only describe the past, so an answer always says what these tests found.
_PROOF = {"technical_signal_validation": "useful", "time_series": "has_edge", "statistical_analysis": "has_memory"}


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: str = Field(description="One of the task ids")
    instrument: str | None = Field(description="Symbol from the list, or null")
    agents: list[str] = Field(description="Agent ids that should run")


class Commentary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str = Field(description="Answer to the question in at most 180 words, plain English")
    against: list[str] = Field(description="What speaks against the main view")


_PLANNER = (
    "You plan work for a paper-trading research application. Choose the task id, the instrument symbol if the question "
    "names one, and at most 20 agent ids that answer the question. Use only the ids listed."
)
_WRITER = (
    "You explain the results of calculations to a person who trades on paper. Use only facts and numbers that appear "
    "in the evidence, and do not compute new numbers. Never promise an outcome. Say what speaks against the view and "
    "what is missing. The opinions describe the past: say whether any of the tests of prediction was supported. If the "
    "evidence does not point one way, say that there is no trade to make. Plain English."
)


class Supervisor:
    def __init__(self, runner: AgentRunner, gateway: AIGateway) -> None:
        self._runner, self._ai = runner, gateway

    def ask(
        self,
        data: PlatformData,
        question: str,
        *,
        instrument: str | None = None,
        timeframe: Timeframe = Timeframe.D1,
    ) -> dict[str, Any]:
        question = " ".join(question.split())
        if not 3 <= len(question) <= 2000:
            raise InvalidRequestError("Ask a question of 3 to 2,000 characters.")
        named = instruments_in(question)
        chosen = get_instrument(instrument).symbol if instrument else next(iter(named), None)
        plan, planned_by = self._plan(question, chosen, data.caller)
        kind, chosen = task(plan.task), plan.instrument or chosen
        session_id = f"ask_{uuid.uuid4().hex[:20]}"
        answer: dict[str, Any] = {
            "session_id": session_id, "question": question, "task": kind.id, "task_title": kind.title,
            "instrument": chosen, "also_named": [n for n in named if n != chosen] if kind.needs_instrument else [],
            "timeframe": timeframe.value, "planned_by": planned_by, "disclaimer": DISCLAIMER,
        }  # fmt: skip
        if kind.needs_instrument and chosen is None:
            answer.update(status="needs_instrument", answer=_WHICH, agents=[], answer_by="rules")
            return answer
        request = AgentRequest(
            data.caller.user_id, chosen, timeframe, 600, data.simulated, {"task_planning": {"question": question}}
        )
        if kind.id == "price_range" and chosen is not None:
            frame, ahead = horizon(question, get_instrument(chosen), timeframe)
            answer.update(timeframe=frame.value, bars_ahead=ahead)
            plan.agents = list(dict.fromkeys(["monte_carlo", *plan.agents]))[:MAX_AGENTS]
            ahead_for = {"monte_carlo": {"bars_ahead": ahead}, "time_series": {"bars_ahead": min(60, ahead)}}
            request = replace(request, timeframe=frame, params={**request.params, **ahead_for})
        if kind.id == "execution" and chosen is not None:
            order, sizing = self._order(question, chosen, request, data, session_id)
            answer["order"] = order
            request = replace(request, params={**request.params, **_order_params(plan.agents, order)})
            rest = [a for a in plan.agents if a != "position_sizing"]
            results = self._runner.run_many(rest, request, data, session_id=session_id) + sizing
        else:
            results = self._runner.run_many(plan.agents, request, data, session_id=session_id)
        if chosen is None and kind.id == "review":
            # Some checks need prices of some instrument; use the one last tested, or the Indian index.
            tested = [r["instrument"] for r in data.experiments() if r["kind"] == "strategy"]
            stand_in = tested[0] if tested else "NIFTY50"
            again = [r.agent_id for r in results if r.status is AgentStatus.NEEDS_INPUT]
            if again:
                more = self._runner.run_many(again, replace(request, instrument=stand_in), data, session_id=session_id)
                by_id = {r.agent_id: r for r in more}
                results = [by_id.get(r.agent_id, r) for r in results]
                answer["stand_in_instrument"] = stand_in
        view = _weigh(results)
        proof = _proof(results)
        real = _real_data(results, data.simulated)
        proposal = None
        if kind.id == "trade_idea" and chosen is not None:
            proposal = self._propose(data, chosen, view, results, real)
            proposal["proven"] = bool(proof["supported"])
        answer.update(
            status="ok",
            agents=[r.as_dict() for r in results],
            summary=dict(Counter(r.status.value for r in results)),
            view=view,
            proof=proof,
            contradictions=_contradictions(results),
            missing=[
                {"agent": r.title, "why": r.summary}
                for r in results
                if r.status in (AgentStatus.NO_DATA, AgentStatus.NEEDS_INPUT, AgentStatus.DENIED)
            ],
            data={"real": real, "sources": _sources(results)},
            proposal=proposal,
        )
        rules_text = _rules_answer(kind.id, chosen, results, view, proof, proposal, real)
        if "bars_ahead" in answer and chosen is not None:
            rules_text = (
                _range_sentence(chosen, Timeframe(answer["timeframe"]), answer["bars_ahead"], results) + rules_text
            )
        if "order" in answer and any(r.status is AgentStatus.OK for r in results):
            rules_text = f"{_order_sentence(answer['order'])}\n{rules_text}"
        if answer["also_named"]:
            rules_text += (
                f"\nThis answer is only about {chosen}. Ask about {', '.join(answer['also_named'])} separately."
            )
        answer.update(answer=rules_text, answer_by="rules", against=_against(results, view))
        self._write(question, answer, results, data.caller)
        self._keep(data, answer, view)
        return answer

    # Planning --------------------------------------------------------------------------------------------------

    def _plan(self, question: str, instrument: str | None, caller: Caller) -> tuple[Plan, str]:
        kind = classify(question)
        fixed = Plan(task=kind, instrument=instrument, agents=agents_for(kind, instrument)[:MAX_AGENTS])
        if not self._ai.available:
            return fixed, "rules"
        catalogue = "\n".join(f"{a.id}: {a.title}" for a in AGENTS.values())
        tasks = "\n".join(f"{t.id}: {t.title}" for t in TASKS)
        prompt = (
            f"Tasks:\n{tasks}\n\nAgents:\n{catalogue}\n\nInstrument already chosen: {instrument}\n\n"
            f"Question: {question}"
        )
        try:
            reply = self._ai.complete(
                AIRequest(AITask.PLAN, _PLANNER, prompt, schema=Plan, max_output_tokens=4_000, user_id=caller.user_id)
            )
        except ProviderUnavailableError as exc:
            log.info("ai_planner_unavailable", extra={"reason": exc.message})
            return fixed, "rules"
        found = reply.data
        if not isinstance(found, Plan) or found.task not in {t.id for t in TASKS}:
            return fixed, "rules"
        agents = [a for a in dict.fromkeys(found.agents) if a in AGENTS][:MAX_AGENTS]
        symbol = instrument
        if symbol is None and found.instrument:
            try:
                symbol = get_instrument(found.instrument).symbol
            except JarvisError:
                symbol = None
        if len(agents) < 3:
            agents = agents_for(found.task, symbol)[:MAX_AGENTS]
        return Plan(task=found.task, instrument=symbol, agents=agents), reply.model

    def _order(
        self, question: str, symbol: str, request: AgentRequest, data: PlatformData, session_id: str
    ) -> tuple[dict[str, Any], list[AgentResult]]:
        """The order that a question is about: its own number, or what is held, or what the account can risk."""
        side, quantity = side_in(question), quantity_in(question)
        order: dict[str, Any] = {"instrument": symbol, "side": side, "quantity": quantity, "from": "question"}
        if quantity is None and side == "sell":
            held = sum(h.quantity for h in data.account.holdings() if h.symbol == symbol and h.quantity > 0)
            order.update({"quantity": held or None, "from": "holding"})
        if order["quantity"] is not None:
            return order, []
        sizing = self._runner.run_many(["position_sizing"], request, data, session_id=session_id)
        fits = float(sizing[0].data.get("quantity") or 0.0) if sizing[0].status is AgentStatus.OK else 0.0
        order.update({"quantity": fits or None, "from": "risk"})
        return order, sizing

    # Proposal ----------------------------------------------------------------------------------------------

    def _propose(
        self, data: PlatformData, symbol: str, view: dict[str, Any], results: list[AgentResult], real: bool | None
    ) -> dict[str, Any]:
        def no(reason: str) -> dict[str, Any]:
            return {"action": "no_trade", "reason": reason}

        if real is None:
            return no("There are no prices to judge from.")
        if not real:
            return no("The prices are simulated, so they say nothing about the market.")
        if view["label"] not in ("leans_up", "leans_down"):
            return no("The evidence does not point clearly one way.")
        if view["confidence"] < 0.2:
            return no("The evidence is too weak.")
        item = get_instrument(symbol)
        side = "buy" if view["label"] == "leans_up" else "sell"
        sign = 1 if side == "buy" else -1
        # A position against the view is closed first. A new order the other way would only stand beside it.
        against = sum(
            abs(h.quantity) for h in data.account.holdings() if h.symbol == item.symbol and h.quantity * sign < 0
        )
        if against > 0:
            return {
                "action": "consider_closing",
                "instrument": item.symbol,
                "held": against,
                "reason": f"You {'have sold short' if sign > 0 else 'hold'} {_size(item, against)}. If you agree with "
                "this view, you can close all or part of it on the trading page. Nothing has been closed.",
            }
        if side == "sell" and not item.short_selling_allowed:
            return no(f"The evidence leans down. You hold no {item.symbol}, and it cannot be sold short here.")
        sizing = next((r for r in results if r.agent_id == "position_sizing" and r.status is AgentStatus.OK), None)
        if sizing is None:
            return no("A position size could not be worked out.")
        quantity = float(sizing.data["quantity"])
        distance = abs(float(sizing.data["entry"]) - float(sizing.data["stop"]))
        if quantity <= 0 or distance <= 0:
            return no(sizing.summary)
        try:
            quote = data.quote(item.symbol)
        except JarvisError as exc:
            return no(exc.message)
        # The stop is placed from the present price, not from the last close, which may lie on the other side.
        entry = quote.ask if sign > 0 else quote.bid
        # The size was worked out at the last close; after a rise it could be worth more than the limits allow.
        quantity = round_down(quantity * min(1.0, float(sizing.data["entry"]) / entry), item.lot_step)
        if quantity < item.min_quantity:
            return no("Even the smallest order would risk too much.")
        order = {
            "instrument": item.symbol, "side": side.upper(), "quantity_lots": quantity, "order_type": "MARKET",
            "stop_loss": item.round_price(entry - sign * distance),
            "take_profit": item.round_price(entry + 2 * sign * distance),
        }  # fmt: skip
        try:
            preview = data.preview_order(order)
        except JarvisError as exc:
            return no(exc.message)
        decision = preview["decision"]
        return {
            "action": "consider_paper_order",
            "order": order,
            "risk_allows": decision["approved"],
            "risk_reasons": decision["reasons"],
            "estimated_fill_price": preview.get("estimated_fill_price"),
            "charges": preview.get("estimated_cost_in_account"),
            "requires_your_approval": True,
            "note": "Nothing has been placed. Check it and place it yourself on the trading page.",
        }

    # Writing ------------------------------------------------------------------------------------------------

    def _write(self, question: str, answer: dict[str, Any], results: list[AgentResult], caller: Caller) -> None:
        if not self._ai.available:
            return
        evidence = {
            "instrument": answer["instrument"], "view": answer["view"], "proposal": answer["proposal"],
            "tests_of_prediction": answer["proof"],
            "data_is_real": answer["data"]["real"], "missing": answer["missing"],
            "agents": [
                {
                    "agent": r.title, "summary": r.summary, "stance": r.stance, "confidence": r.confidence,
                    "warnings": r.warnings, "data": json.dumps(r.data, default=str)[:900],
                }
                for r in results
                if r.status is AgentStatus.OK
            ],
        }  # fmt: skip
        prompt = f"Question: {question}\n\nEvidence:\n{json.dumps(evidence, default=str)}"
        try:
            reply = self._ai.complete(
                AIRequest(AITask.EXPLAIN, _WRITER, prompt, schema=Commentary, user_id=caller.user_id)
            )
        except ProviderUnavailableError as exc:
            answer["answer_checks"] = [exc.message]
            return
        found = reply.data
        if not isinstance(found, Commentary):
            return
        problems = problems_in(" ".join([found.answer, *found.against]), evidence)
        if problems:
            answer["answer_checks"] = problems
            return
        answer.update(answer=found.answer, against=found.against, answer_by=reply.model, ai=reply.as_dict())

    # Record ---------------------------------------------------------------------------------------------------

    def _keep(self, data: PlatformData, answer: dict[str, Any], view: dict[str, Any]) -> None:
        platform = data.platform
        brief = {k: v for k, v in answer.items() if k != "agents"}
        brief["agents"] = [
            {k: a[k] for k in ("agent_id", "title", "status", "summary", "stance", "confidence", "warnings", "run_id")}
            for a in answer["agents"]
        ]
        try:
            with platform.db.session() as db:
                db.add(
                    AnalysisRecord(
                        id=answer["session_id"],
                        user_id=data.caller.user_id,
                        instrument=answer["instrument"] or "-",
                        timeframe=answer["timeframe"],
                        direction=view["label"],
                        report_json=brief,
                        created_at=platform.clock(),
                    )  # fmt: skip
                )
        except Exception as exc:  # the answer matters more than the record of it
            log.error("answer_not_recorded", extra={"error": type(exc).__name__})


def _order_params(agents: list[str], order: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The side and the quantity, for the agents that take them."""
    known = {k: order[k] for k in ("side", "quantity") if order[k] is not None}
    return {a: {k: v for k, v in known.items() if k in AGENTS[a].params.model_fields} for a in agents}


def _size(item: Instrument, quantity: float) -> str:
    """ "40 shares of RELIANCE.NS" or "0.5 BTC (BTCUSD)"."""
    return item.sized(quantity) + (f" of {item.symbol}" if item.quantity_unit.islower() else f" ({item.symbol})")


def _order_sentence(order: dict[str, Any]) -> str:
    symbol, side = order["instrument"], order["side"]
    if order["quantity"] is None:
        return f"Plan to {side} {symbol}. No size fits the account's risk limit, so the plan uses a small example."
    size = _size(get_instrument(symbol), order["quantity"])
    why = {
        "question": "", "holding": ", which is all you hold",
        "risk": ". You gave no number, so this size is the most that keeps the loss at its stop within your limit",
    }[order["from"]]  # fmt: skip
    return f"Plan to {side} {size}{why}."


def _range_sentence(symbol: str, frame: Timeframe, ahead: int, results: list[AgentResult]) -> str:
    """The range that answers "how far could it move?", and how often such a range held before."""
    found = next((r for r in results if r.agent_id == "monte_carlo" and r.status is AgentStatus.OK), None)
    if found is None:
        return ""
    item = get_instrument(symbol)
    unit = {Timeframe.D1: "day", Timeframe.H1: "hour", Timeframe.W1: "week"}.get(frame, f"{frame.value} bar")
    if unit in ("day", "hour") and item.calendar.kind != "continuous":
        unit = f"trading {unit}"
    low, high = (number(v, item.precision) for v in found.data["range_90"])
    record = found.data["track_record"]
    share = f"{record['held']} of {counted(record['periods'], 'earlier period')}"
    past = {
        "too_few": "There is too little history to check such a range.",
        "too_narrow": f"In the past such a range held in only {share}, so larger moves are likely.",
    }.get(record["verdict"], f"Such a range held in {share}.")
    return (
        f"{symbol} closed at {number(found.data['last_price'], item.precision)}. In 9 of 10 cases it should be between "
        f"{low} and {high} in {counted(ahead, unit)}, going by past moves sized for how much it swings now. {past}\n"
    )


def _weigh(results: list[AgentResult]) -> dict[str, Any]:
    """Weighs the opinions by their confidence. Agreement matters as much as strength."""
    views = [
        (float(r.stance), float(r.confidence or 0.0), r)
        for r in results
        if r.status is AgentStatus.OK and r.stance is not None and (r.confidence or 0.0) > 0.05
    ]
    total = sum(c for _, c, _ in views)
    if not views or total <= 0:
        return {"label": "no_view", "score": None, "confidence": 0.0, "agreement": None, "views": 0}
    score = sum(s * c for s, c, _ in views) / total
    direction = 1 if score >= 0 else -1
    agreement = sum(c for s, c, _ in views if s * direction > 0.05) / total
    strength = sum(c for _, c, _ in views) / len(views)
    confidence = min(0.7, strength * agreement * min(1.0, len(views) / 5))
    if abs(score) < 0.15 or agreement < 0.6:
        label = "mixed"
    else:
        label = "leans_up" if score > 0 else "leans_down"
    return {
        "label": label, "score": round(score, 3), "confidence": round(confidence, 3), "agreement": round(agreement, 3),
        "views": len(views),
    }  # fmt: skip


def _proof(results: list[AgentResult]) -> dict[str, list[str]]:
    """The tests of whether anything predicts the next move, and the ones that found support for it."""
    tested, supported = [], []
    for r in results:
        if r.status is not AgentStatus.OK:
            continue
        if r.agent_id in _PROOF:
            found = bool(r.data.get(_PROOF[r.agent_id]))
        elif r.data.get("evidence") in ("some", "weak", "none"):
            found = r.data["evidence"] == "some"
        else:
            continue
        tested.append(r.title)
        if found:
            supported.append(r.title)
    return {"tested": tested, "supported": supported}


def _proof_sentence(proof: dict[str, list[str]]) -> str:
    count, found = len(proof["tested"]), proof["supported"]
    if not count:
        return " Nothing was tested that could predict the next move, so this is not a forecast."
    if not found:
        none = "the one test found nothing" if count == 1 else f"none of the {count} tests found anything"
        return f" This describes the past and is not a forecast: {none} that predicts the next move better than chance."
    names = ", ".join(found)
    return f" {len(found)} of {counted(count, 'test')} found some support for predicting the next move: {names}."


def _contradictions(results: list[AgentResult]) -> list[str]:
    strong = [r for r in results if r.stance is not None and (r.confidence or 0) >= 0.25]
    up = [r.title for r in strong if (r.stance or 0) >= 0.4]
    down = [r.title for r in strong if (r.stance or 0) <= -0.4]
    if up and down:
        return [f"{', '.join(up[:3])} point up while {', '.join(down[:3])} point down."]
    return []


def _against(results: list[AgentResult], view: dict[str, Any]) -> list[str]:
    direction = 1 if (view["score"] or 0) >= 0 else -1
    opposed = sorted(
        (r for r in results if r.stance is not None and r.stance * direction < -0.1),
        key=lambda r: -(r.confidence or 0),
    )
    return [f"{r.title}: {r.summary}" for r in opposed[:3]]


def _real_data(results: list[AgentResult], simulated: bool) -> bool | None:
    """Whether every price behind the answer was real. ``None`` when no price was used at all."""
    if simulated:
        return False
    flags = [r.is_real_data for r in results if r.is_real_data is not None]
    return all(flags) if flags else None


def _sources(results: list[AgentResult]) -> list[dict[str, Any]]:
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for r in results:
        for s in r.sources:
            key = (str(s.get("symbol")), str(s.get("source")))
            found.setdefault(key, {k: s.get(k) for k in ("symbol", "source", "data_class", "last_bar", "price_time")})
    return list(found.values())[:30]


_LEAN = {"leans_up": "leans up", "leans_down": "leans down", "mixed": "is mixed", "no_view": "gives no direction"}


def _rules_answer(
    kind: str, symbol: str | None, results: list[AgentResult], view: dict[str, Any], proof: dict[str, list[str]],
    proposal: dict[str, Any] | None, real: bool | None,
) -> str:  # fmt: skip
    """The answer written by fixed rules, used when no model is set up."""
    done = [r for r in results if r.status is AgentStatus.OK]
    if not done:
        unpriced = [r.summary for r in results if r.status is AgentStatus.NO_DATA]
        if symbol is not None and unpriced:
            # "No D1 bars for XAUUSD. Set JARVIS_... to use ...": the second part is what a person can act on.
            own = next((m for m in unpriced if m.startswith("No ") and symbol in m), unpriced[0])
            advice = own.split(f"for {symbol}. ", 1)[-1]
            name = get_instrument(symbol).name
            return f"I could not answer this, because no connected source has prices for {symbol} ({name}). {advice}"
        return f"I could not answer this: {next((r.summary for r in results), 'Nothing could be run.')}"
    lines = []
    if real is False:
        lines.append("Warning: these results rest on simulated prices and say nothing about any real market.")
    if kind in ("market_analysis", "trade_idea") and symbol is not None:
        lines.append(f"{symbol}: the evidence {_LEAN[view['label']]}" + (
            f", with {int(view['agreement'] * 100 + 0.5)}% of the weighted opinions agreeing."
            if view["agreement"] is not None else ".") + _proof_sentence(proof))  # fmt: skip
        ranked = sorted(
            (r for r in done if r.stance is not None), key=lambda r: -abs(r.stance or 0) * (r.confidence or 0)
        )
        lines += [f"- {r.title}: {r.summary}" for r in ranked[:4]]
        regime = next((r for r in done if r.agent_id == "regime_detection"), None)
        if regime is not None and regime not in ranked[:4]:
            lines.append(f"- {regime.title}: {regime.summary}")
    elif kind == "price_range":
        lines.append(f"It does not say which way.{_proof_sentence(proof)}")
        lines += [f"- {r.title}: {r.summary}" for r in done[:6]]
    else:
        idle = Counter(r.summary for r in results if r.status is AgentStatus.NOT_APPLICABLE).most_common(1)
        if kind == "portfolio_risk" and idle and idle[0][1] >= 3:
            lines.append(idle[0][0])
        lines += [f"- {r.title}: {r.summary}" for r in done[:9]]
    if proposal is not None:
        if proposal["action"] == "no_trade":
            lines.append(f"No trade. {proposal['reason']}")
        elif proposal["action"] == "consider_closing":
            lines.append(proposal["reason"])
        else:
            order = proposal["order"]
            allowed = (
                "would accept it"
                if proposal["risk_allows"]
                else f"would refuse it: {' '.join(proposal['risk_reasons'][:2])}"
            )
            lines.append(
                f"A paper order you could consider{'' if proposal['proven'] else ' as practice'}: "
                f"{order['side'].lower()} {plain(order['quantity_lots'])} "
                f"{order['instrument']} with a stop at {plain(order['stop_loss'])}. The risk layer {allowed}"
                f"{'' if allowed.endswith('.') else '.'} Nothing has been placed."
            )
    warnings: dict[str, str] = {}
    for r in done:
        for warning in r.warnings:
            warnings.setdefault(warning, r.title)
    lines += [f"Warning from {title}: {warning}" for warning, title in list(warnings.items())[:3]]
    missing = sum(r.status in (AgentStatus.NO_DATA, AgentStatus.NEEDS_INPUT) for r in results)
    if missing:
        lines.append(f"{counted(missing, 'agent')} lacked data or figures from you.")
    return "\n".join(lines)
