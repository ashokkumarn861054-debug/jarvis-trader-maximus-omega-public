"""Registering, signing in, API keys, preferences, export, and account administration."""

from __future__ import annotations

import ipaddress
import sys
from datetime import UTC, datetime
from typing import Annotated, Any

import segno
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from apps.api.deps import SESSION_COOKIE, Requires, caller_address, get_container, request_is_https
from apps.api.proof import Proof
from apps.mcp.address import is_this_computer
from apps.mcp.bundle import build_bundle, manifest
from core.exceptions import InvalidRequestError, ProviderUnavailableError
from infrastructure.database.models import UserRecord
from services.accounts.permissions import ADMIN, KEY_SCOPES, MANAGE, READ, ROLES, SCOPES, Principal, role_scopes

router = APIRouter(prefix="/api/v1", tags=["Accounts"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Owner = Annotated[Principal, Depends(Requires(MANAGE))]
Admin = Annotated[Principal, Depends(Requires(ADMIN))]


class Credentials(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=8, max_length=1024)
    #: Pages ask for a cookie that scripts cannot read. Programs leave this off and use the token.
    cookie: bool = False


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=8, max_length=1024)
    cookie: bool = False


class PasswordConfirmation(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


class FactorCode(BaseModel):
    code: str = Field(min_length=6, max_length=12)


class KeyRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    scopes: str | list[str] = READ
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class PreferenceChanges(BaseModel):
    default_instrument: str | None = Field(default=None, max_length=40)
    default_timeframe: str | None = Field(default=None, max_length=10)
    default_risk_pct: float | None = Field(default=None, gt=0.0, le=0.02)
    watchlist: list[str] | None = Field(default=None, max_length=50)
    settings: dict[str, Any] | None = None


class UserChange(BaseModel):
    role: str | None = None
    active: bool | None = None


def _session_response(request: Request, response: Response, user: UserRecord, cookie: bool) -> dict[str, Any]:
    container = get_container(request)
    token = container.accounts.issue_token(user)
    body: dict[str, Any] = {"user_id": user.id, "email": user.email, "role": user.role}
    if not cookie:
        # The token type.
        return {**body, "access_token": token, "token_type": "bearer"}  # nosec B105
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=container.settings.session_ttl_minutes * 60,
        httponly=True,
        samesite="strict",
        secure=container.settings.is_strict or request_is_https(request),
        path="/",
    )
    return body


@router.get("/auth/config")
def sign_in_options(request: Request) -> dict[str, Any]:
    """What the sign-in page needs to know before anyone signs in."""
    container = get_container(request)
    return {
        "registration_open": container.accounts.can_register(),
        "app": container.settings.app_name,
        "version": container.settings.version,
        "live_trading_enabled": container.settings.live_trading_enabled,
        "simulation_enabled": container.settings.simulation_enabled,
    }


def _from_another_computer(request: Request) -> bool:
    address = caller_address(request)
    try:
        ipaddress.ip_address(address)
    except ValueError:
        return False  # Whatever comes over a network has an address.
    return not is_this_computer(address)


@router.post("/auth/register")
def register(body: Credentials, request: Request, response: Response) -> dict[str, Any]:
    """Create an account. The first one on a server is its administrator."""
    container = get_container(request)
    user = container.accounts.register(body.email, body.password, from_afar=_from_another_computer(request))
    container.paper.ensure_account(user.id)
    return _session_response(request, response, user, body.cookie)


@router.post("/auth/login")
def sign_in(body: Credentials, request: Request, response: Response) -> dict[str, Any]:
    """Sign in. Sets the browser cookie, or returns a token when ``cookie`` is false."""
    user = get_container(request).accounts.sign_in(body.email, body.password, caller_address(request))
    return _session_response(request, response, user, body.cookie)


@router.post("/auth/logout")
def sign_out(request: Request, response: Response, caller: Reader, everywhere: bool = False) -> dict[str, Any]:
    """Forget this browser. With ``everywhere``, end every session of the account."""
    if everywhere:
        caller.require(MANAGE)
        get_container(request).accounts.sign_out_everywhere(caller.user_id)
    response.delete_cookie(SESSION_COOKIE, path="/", samesite="strict", httponly=True)
    return {"status": "signed_out", "everywhere": everywhere}


@router.get("/auth/me")
def me(request: Request, caller: Reader) -> dict[str, Any]:
    """Who is calling, and what they may do."""
    return {
        "user_id": caller.user_id,
        "email": caller.email,
        "role": caller.role,
        "permissions": sorted(caller.scopes),
        "signed_in_with": caller.method,
        "live_trading_enabled": get_container(request).settings.live_trading_enabled,
    }


@router.put("/auth/password")
def change_password(body: PasswordChange, request: Request, response: Response, caller: Owner) -> dict[str, Any]:
    """Change the password and end every other session."""
    accounts = get_container(request).accounts
    user = accounts.change_password(caller.user_id, body.current_password, body.new_password, caller_address(request))
    return _session_response(request, response, user, body.cookie)


@router.get("/auth/second-step")
def second_step(request: Request, caller: Owner) -> dict[str, Any]:
    """Whether an authenticator app is set up. Real-money trading needs one."""
    return get_container(request).accounts.second_factor(caller.user_id)


@router.post("/auth/second-step")
def start_second_step(body: PasswordConfirmation, request: Request, caller: Owner) -> dict[str, Any]:
    """Begin to set up an authenticator app. The answer holds the key once, as text and as squares for a picture."""
    made = get_container(request).accounts.start_second_factor(caller.user_id, body.password, caller_address(request))
    code = segno.make(made["address"], error="m", micro=False)
    return {**made, "squares": ["".join("1" if dark else "0" for dark in row) for row in code.matrix]}


@router.post("/auth/second-step/confirm")
def confirm_second_step(body: FactorCode, request: Request, caller: Owner) -> dict[str, Any]:
    """Finish the setup with the first code from the app."""
    return get_container(request).accounts.confirm_second_factor(caller.user_id, body.code, caller_address(request))


@router.post("/auth/second-step/remove")
def remove_second_step(body: Proof, request: Request, caller: Owner) -> dict[str, str]:
    """Stop using the authenticator app. Any permission for real money ends with it."""
    get_container(request).accounts.remove_second_factor(
        caller.user_id, body.password, body.code, caller_address(request)
    )
    return {"status": "removed"}


@router.delete("/auth/account")
def delete_account(body: PasswordConfirmation, request: Request, response: Response, caller: Owner) -> dict[str, Any]:
    """Delete the account with all its data and stored images. This cannot be undone."""
    get_container(request).accounts.delete_account(caller.user_id, body.password, caller_address(request))
    response.delete_cookie(SESSION_COOKIE, path="/", samesite="strict", httponly=True)
    return {"status": "deleted", "user_id": caller.user_id}


@router.get("/permissions")
def permissions(caller: Reader) -> dict[str, Any]:
    """Every permission, the roles that hold it, and what your API keys may ask for."""
    return {
        "scopes": SCOPES,
        "roles": {name: sorted(scopes) for name, scopes in ROLES.items()},
        "api_key_scopes": [s for s in KEY_SCOPES if s in role_scopes(caller.role)],
        "yours": sorted(caller.scopes),
    }


@router.get("/keys")
def list_keys(request: Request, caller: Owner) -> list[dict[str, Any]]:
    """Your API keys. The secret itself is never shown again."""
    return get_container(request).accounts.keys(caller.user_id)


@router.post("/keys")
def create_key(body: KeyRequest, request: Request, caller: Owner) -> dict[str, Any]:
    """Create an API key. The full key appears once, in this answer. An API key cannot create another."""
    return get_container(request).accounts.create_key(caller, body.name, body.scopes, body.expires_in_days)


@router.delete("/keys/{key_id}")
def revoke_key(key_id: str, request: Request, caller: Owner) -> dict[str, Any]:
    """Revoke one of your API keys at once."""
    get_container(request).accounts.revoke_key(caller.user_id, key_id)
    return {"status": "revoked", "key_id": key_id}


@router.get("/preferences")
def get_preferences(request: Request, caller: Reader) -> dict[str, Any]:
    """Your settings."""
    return get_container(request).accounts.preferences(caller.user_id)


@router.get("/mcp/bundle", response_class=Response)
async def claude_connection(request: Request, caller: Owner) -> Response:
    """The file that adds this application to the Claude app on the same computer. It holds no key."""
    here = request.url
    if not (is_this_computer(here.hostname or "") and is_this_computer(caller_address(request))):
        # It names folders of this computer, so elsewhere it would neither work nor be anyone's business.
        raise InvalidRequestError("Open this page on the computer where APEX-QUANTUM runs, and get the file there.")
    try:
        from apps.mcp.server import Application, build_server
    except ImportError as exc:
        raise ProviderUnavailableError("The 'mcp' package is missing. Run: pip install -r requirements.txt") from exc
    url = f"{here.scheme}://{here.netloc}"
    tools = await build_server(Application(url, "none")).list_tools()
    details = manifest(url, {t.name: t.title or t.name for t in tools}, python=sys.executable, platform=sys.platform)
    return Response(
        build_bundle(details),
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="apex-quantum.mcpb"'},
    )


@router.put("/preferences")
def update_preferences(body: PreferenceChanges, request: Request, caller: Owner) -> dict[str, Any]:
    """Change your settings."""
    changed = get_container(request).accounts.update_preferences(caller.user_id, body.model_dump())
    return {"status": "updated", **changed}


@router.get("/history/export")
def export_history(request: Request, caller: Owner) -> dict[str, Any]:
    """Everything stored about you, without password and key hashes."""
    data = get_container(request).accounts.export(caller.user_id)
    return {
        "user_id": caller.user_id,
        "exported_at": datetime.now(UTC).isoformat(),
        "analyses_count": len(data["analyses"]),
        "orders_count": len(data["demo_orders"]),
        "analyses": [row["report_json"] for row in data["analyses"]],
        "orders": data["demo_orders"],
        "tables": data,
    }


@router.get("/admin/users")
def list_users(request: Request, caller: Admin) -> list[dict[str, Any]]:
    """Every account on this server."""
    return get_container(request).accounts.users()


@router.put("/admin/users/{user_id}")
def update_user(user_id: str, body: UserChange, request: Request, caller: Admin) -> dict[str, Any]:
    """Change a role or switch an account off. The person's sessions end at once."""
    return get_container(request).accounts.update_user(caller.user_id, user_id, role=body.role, active=body.active)
