"""Risk limits, the risk page, and stress tests."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from apps.api.deps import Requires, get_container
from apps.api.proof import Proof, prove
from core.contracts.vocabulary import Timeframe
from services.accounts.permissions import ANALYZE, MANAGE, READ, Principal
from services.risk.analytics import position_stress

router = APIRouter(prefix="/api/v1", tags=["Risk"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Analyst = Annotated[Principal, Depends(Requires(ANALYZE))]
Owner = Annotated[Principal, Depends(Requires(MANAGE))]


class LimitsRequest(Proof):
    """Making a limit looser needs the password, and a code once an authenticator app is set up."""

    model_config = ConfigDict(allow_inf_nan=False)

    limits: dict[str, float]
    reason: str = Field(default="", max_length=300)


class PositionStressRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    instrument: str = Field(max_length=40)
    timeframe: str = "D1"
    #: Shares, coins, or lots. Negative for a short position.
    position_lots: float = Field(ge=-1_000_000.0, le=1_000_000.0)
    account_equity: float = Field(gt=0.0)


@router.get("/risk/policy")
def risk_policy(request: Request, caller: Reader) -> dict[str, Any]:
    """The server's limits, your own, and the ones in force. Yours can only make them stricter."""
    container = get_container(request)
    return {
        "platform": container.risk_authority.policy.as_dict(),
        "yours": container.accounts.risk_limits(caller.user_id),
        "in_force": container.paper.user_limits(caller.user_id).as_dict(),
        "jurisdiction": container.settings.jurisdiction,
    }


@router.put("/risk/limits")
def set_limits(body: LimitsRequest, request: Request, caller: Owner) -> dict[str, Any]:
    """Replace your own limits. An API key cannot do this, so a leaked key cannot loosen them."""
    container = get_container(request)
    # JSON has one kind of number. Whole ones become integers, which count limits need.
    limits = {k: int(v) if float(v).is_integer() else v for k, v in body.limits.items()}
    loosened = container.accounts.loosened_limits(caller.user_id, limits, container.risk_authority.policy)
    if loosened:
        prove(request, caller, body)
    container.accounts.set_risk_limits(caller.user_id, limits, loosened=loosened, reason=body.reason)
    return {
        "yours": container.accounts.risk_limits(caller.user_id),
        "in_force": container.paper.user_limits(caller.user_id).as_dict(),
        "loosened": loosened,
    }


@router.get("/risk/limits/history")
def limit_history(request: Request, caller: Reader) -> list[dict[str, Any]]:
    """Every version of your limits, newest first, with what was made looser and why."""
    return get_container(request).accounts.risk_limit_versions(caller.user_id)


@router.get("/risk/dashboard")
def dashboard(request: Request, caller: Reader) -> dict[str, Any]:
    """Exposure, possible losses, concentration, correlation, stress scenarios, and time to exit."""
    container = get_container(request)
    with container.heavy_work():
        return container.risk_dashboard.report(caller.user_id)


@router.post("/research/stress-test")
def stress_test(body: PositionStressRequest, request: Request, caller: Analyst) -> dict[str, Any]:
    """What sudden moves would do to one position, in the instrument's own currency."""
    container = get_container(request)
    item = container.market_data.resolve(body.instrument)
    series = container.market_data.get_candles(item.symbol, Timeframe.parse(body.timeframe), 260)
    value = body.position_lots * item.contract_size * float(series.closes[-1])
    result = position_stress(series, item.calendar, value, body.account_equity)
    return {
        "instrument": item.symbol,
        "currency": item.quote_currency,
        "position_value": round(value, 2),
        **result,
        "data": series.provenance(),
    }
