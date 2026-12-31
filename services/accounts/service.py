"""Accounts, sign-in, sessions, API keys, preferences, export, and deletion."""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Table, delete, func, select, text, update
from sqlalchemy.orm import Session

from core.configuration.settings import Settings
from core.contracts.vocabulary import Timeframe
from core.exceptions import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    SecurityError,
    StepUpRequiredError,
)
from core.observability import get_logger
from core.security import totp
from core.security.crypto import (
    DUMMY_PASSWORD_HASH,
    create_signed_token,
    decrypt_aes_256_gcm,
    encrypt_aes_256_gcm,
    hash_password,
    password_needs_rehash,
    password_problem,
    verify_password,
    verify_signed_token,
)
from core.security.guards import LoginGuard, safe_join_path
from infrastructure.database.models import (
    ApiKeyRecord,
    Base,
    LiveAuthorizationRecord,
    OrderIntentRecord,
    RiskLimitVersionRecord,
    RiskSettingsRecord,
    ScreenshotRecord,
    SecondFactorRecord,
    UserPreferenceRecord,
    UserRecord,
)
from infrastructure.database.session import DatabaseManager
from services.accounts.permissions import ROLES, Principal, parse_key_scopes, role_scopes, stored_key_scopes
from services.execution.gateway.states import OPEN, UNRESOLVED
from services.markets.instruments import get_instrument
from services.risk.policy import RiskPolicy, validate_limits

log = get_logger(__name__)

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)+$")
_REGISTRATION_LOCK = 0x4A524547  # "JREG"
_MAX_KEYS = 25
_MAX_WATCHLIST = 50
#: Never exported: secrets, and hashes that stand for them.
_WITHHELD_COLUMNS = frozenset(
    {
        "password_hash",
        "key_hash",
        "storage_filename",
        "session_version",
        "secret_blob",
        "last_step",
        "credentials_blob",
        "credentials_id",
        "account_hash",
        "process_id",
    }
)

DEFAULT_WATCHLISTS: dict[str, tuple[str, ...]] = {
    "IN": ("NIFTY50", "BANKNIFTY", "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "INFY.NS", "BTCUSD", "USDINR"),
}
#: Coins and currencies have prices without any key, so a new account always shows some.
_OTHER_WATCHLIST = ("EURUSD", "GBPUSD", "USDJPY", "BTCUSD", "ETHUSD")


def owned_tables() -> list[Table]:
    """Every table with rows that belong to one person, children before parents."""
    return [t for t in reversed(Base.metadata.sorted_tables) if "user_id" in t.columns]


class AccountService:
    def __init__(
        self,
        db: DatabaseManager,
        settings: Settings,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        guard: LoginGuard | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._guard = guard or LoginGuard(settings.login_max_failures, settings.login_lockout_seconds)

    # Registering and signing in -------------------------------------------------------------------------

    def registration_problem(self, db: Session) -> str | None:
        """Why nobody can register right now, or ``None``."""
        if not self._settings.registration_open:
            return "Registration is closed on this server. Ask its operator for an account."
        if self._settings.upstox_private_use and db.execute(select(func.count(UserRecord.id))).scalar_one() > 0:
            return "This server uses Upstox prices, which are for one person's private use, so it has one account."
        return None

    def can_register(self) -> bool:
        with self._db.read_session() as db:
            return self.registration_problem(db) is None

    @staticmethod
    def _email(raw: str) -> str:
        email = raw.strip().lower()
        if len(email) > 255 or not _EMAIL.match(email):
            raise InvalidRequestError("Enter a valid email address.")
        return email

    @staticmethod
    def _new_hash(password: str, email: str = "") -> str:
        problem = password_problem(password, email)
        if problem is not None:
            raise SecurityError(problem, code="WEAK_PASSWORD")
        return hash_password(password)

    def register(
        self, email: str, password: str, *, role: str | None = None, force: bool = False, from_afar: bool = False
    ) -> UserRecord:
        """Create an account. The first one on a server becomes its administrator.

        ``force`` is for the operator's command line, which works while registration is closed. ``from_afar`` says that
        the request came from another computer, which cannot become the administrator of this one.
        """
        address = self._email(email)
        if role is not None and role not in ROLES:
            raise InvalidRequestError(f"Unknown role. Choose from {', '.join(ROLES)}.")
        hashed = self._new_hash(password, address)
        with self._db.session() as db:
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _REGISTRATION_LOCK})
            problem = None if force else self.registration_problem(db)
            if problem is not None:
                raise PermissionDeniedError(problem)
            if db.execute(select(UserRecord.id).where(UserRecord.email == address)).first() is not None:
                raise ConflictError("Email is already registered.")
            first = db.execute(select(UserRecord.id).limit(1)).first() is None
            if first and from_afar and not force:
                raise PermissionDeniedError(
                    "The first account is the administrator, so it is made on the computer that runs APEX-QUANTUM. "
                    "Open the page there, or run: python -m scripts.manage_users create EMAIL"
                )
            user = UserRecord(
                id=f"usr_{uuid.uuid4().hex[:20]}",
                email=address,
                password_hash=hashed,
                role=role or ("admin" if first else "trader"),
                session_version=0,
                is_active=True,
            )
            db.add(user)
            db.flush()
            self._db.append_audit_event(db, "USER_REGISTERED", user.id, {"role": user.role})
        return user

    def sign_in(self, email: str, password: str, address: str) -> UserRecord:
        """Check a password. Wrong password and unknown account look the same, and take the same time."""
        account = email.strip().lower()[:255]
        self._guard.check(address, account)
        with self._db.read_session() as db:
            user = db.execute(
                select(UserRecord).where(UserRecord.email == account, UserRecord.is_active.is_(True))
            ).scalar_one_or_none()
        # The slow password check runs outside any transaction, so it never holds a database lock.
        correct = verify_password(password, user.password_hash if user is not None else DUMMY_PASSWORD_HASH)
        if user is None or not correct:
            self._guard.failed(address, account)
            log.info("sign_in_failed", extra={"address": address})
            if user is not None:
                with self._db.session() as db:
                    self._db.append_audit_event(db, "USER_LOGIN_FAILED", user.id, {})
            raise SecurityError("Invalid email or password.", code="INVALID_CREDENTIALS")
        self._guard.succeeded(address, account)
        with self._db.session() as db:
            row = db.get(UserRecord, user.id)
            if row is None or not row.is_active:
                raise SecurityError("Invalid email or password.", code="INVALID_CREDENTIALS")
            row.last_login_at = self._clock()
            if password_needs_rehash(row.password_hash):
                row.password_hash = hash_password(password)
            self._db.append_audit_event(db, "USER_LOGIN", row.id, {})
        return user

    # Sessions -------------------------------------------------------------------------------------------

    def issue_token(self, user: UserRecord) -> str:
        return create_signed_token(
            {"sub": user.id, "sv": user.session_version}, self._settings.secret_key, self._settings.session_ttl_minutes
        )

    def from_token(self, token: str, *, cookie: bool = False) -> Principal:
        payload = verify_signed_token(token, self._settings.secret_key)
        with self._db.read_session() as db:
            user = db.get(UserRecord, str(payload.get("sub", "")))
        if user is None or not user.is_active:
            raise SecurityError("User account not found or inactive.", code="INVALID_TOKEN")
        if payload.get("sv") != user.session_version:
            raise SecurityError("This session was signed out. Sign in again.", code="TOKEN_REVOKED")
        return Principal(user.id, user.email, user.role, role_scopes(user.role), "cookie" if cookie else "session")

    def from_key(self, raw_key: str) -> Principal:
        digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        now = self._clock()
        with self._db.read_session() as db:
            found = db.execute(
                select(ApiKeyRecord, UserRecord)
                .join(UserRecord, UserRecord.id == ApiKeyRecord.user_id)
                .where(ApiKeyRecord.key_hash == digest)
            ).one_or_none()
        if found is None or found[0].is_revoked or not found[1].is_active:
            raise SecurityError("Invalid or revoked API key.", code="INVALID_API_KEY")
        key, user = found
        if key.expires_at is not None and key.expires_at <= now:
            raise SecurityError("This API key has expired.", code="API_KEY_EXPIRED")
        if key.last_used_at is None or now - key.last_used_at > timedelta(minutes=5):
            with self._db.session() as db:
                db.execute(update(ApiKeyRecord).where(ApiKeyRecord.id == key.id).values(last_used_at=now))
        return Principal(user.id, user.email, user.role, stored_key_scopes(key.scopes, user.role), "api_key", key.id)

    def _end_sessions(self, db: Session, user: UserRecord, reason: str) -> None:
        """Sign a person out everywhere. A permission for real money was given in one of those sessions, so it ends
        too."""
        user.session_version += 1
        self._end_permissions(db, user.id, reason)

    def _end_permissions(self, db: Session, user_id: str, reason: str) -> None:
        db.execute(
            update(LiveAuthorizationRecord)
            .where(LiveAuthorizationRecord.user_id == user_id, LiveAuthorizationRecord.ended_at.is_(None))
            .values(ended_at=self._clock(), end_reason=reason)
        )

    def sign_out_everywhere(self, user_id: str) -> None:
        with self._db.session() as db:
            self._end_sessions(db, self._user(db, user_id), "you signed out everywhere")
            self._db.append_audit_event(db, "USER_SESSIONS_REVOKED", user_id, {})

    def change_password(self, user_id: str, current: str, new: str, address: str) -> UserRecord:
        """Change a password and end every other session."""
        self._confirm(user_id, current, address)
        with self._db.read_session() as db:
            email = self._user(db, user_id).email
        hashed = self._new_hash(new, email)
        with self._db.session() as db:
            user = self._user(db, user_id)
            user.password_hash = hashed
            self._end_sessions(db, user, "the password was changed")
            self._db.append_audit_event(db, "USER_PASSWORD_CHANGED", user_id, {})
        return user

    def _confirm(self, user_id: str, password: str, address: str, *, settled: bool = True) -> None:
        """Check the password. ``settled`` is false when a code is still to come: wrong codes have to add up, and a
        right password must not set their count back to nothing."""
        self._guard.check(address, user_id)
        with self._db.read_session() as db:
            stored = self._user(db, user_id).password_hash
        if not verify_password(password, stored):
            self._guard.failed(address, user_id)
            raise SecurityError("The password is not correct.", code="INVALID_CREDENTIALS")
        if settled:
            self._guard.succeeded(address, user_id)

    @staticmethod
    def _user(db: Session, user_id: str) -> UserRecord:
        user = db.get(UserRecord, user_id)
        if user is None:
            raise NotFoundError("Account not found.")
        return user

    # Second step ----------------------------------------------------------------------------------------

    @staticmethod
    def _factor_label(user_id: str) -> bytes:
        """Ties the encrypted secret to its owner, so a row copied to someone else cannot be read."""
        return f"second-factor:{user_id}".encode()

    def second_factor(self, user_id: str) -> dict[str, Any]:
        with self._db.read_session() as db:
            row = db.get(SecondFactorRecord, user_id)
        ready = row is not None and row.confirmed_at is not None
        return {"enabled": ready, "since": row.confirmed_at.isoformat() if ready and row and row.confirmed_at else None}

    def start_second_factor(self, user_id: str, password: str, address: str) -> dict[str, Any]:
        """Make a secret for an authenticator app. It counts only after :meth:`confirm_second_factor`."""
        self._confirm(user_id, password, address)
        secret = totp.new_secret()
        blob = encrypt_aes_256_gcm(secret, self._settings.encryption_key, self._factor_label(user_id))
        with self._db.session() as db:
            email = self._user(db, user_id).email
            row = db.get(SecondFactorRecord, user_id)
            if row is not None and row.confirmed_at is not None:
                raise ConflictError("An authenticator app is already set up. Remove it first.")
            if row is None:
                row = SecondFactorRecord(user_id=user_id)
                db.add(row)
            row.secret_blob, row.last_step, row.created_at = blob, 0, self._clock()
        return {
            "secret": totp.secret_text(secret),
            "address": totp.setup_address(secret, email, self._settings.app_name),
        }

    def _use_code(self, db: Session, row: SecondFactorRecord, code: str) -> bool:
        """Check a code and mark it as used, inside the caller's transaction."""
        secret = decrypt_aes_256_gcm(row.secret_blob, self._settings.encryption_key, self._factor_label(row.user_id))
        step = totp.matching_step(secret, code, self._clock(), row.last_step)
        if step is None:
            return False
        row.last_step = step
        return True

    def confirm_second_factor(self, user_id: str, code: str, address: str) -> dict[str, Any]:
        """Turn the second step on once the app shows a right code."""
        self._guard.check(address, user_id)
        with self._db.session() as db:
            row = db.get(SecondFactorRecord, user_id)
            if row is None:
                raise NotFoundError("Set up an authenticator app first.")
            correct = self._use_code(db, row, code)
            if correct and row.confirmed_at is None:
                row.confirmed_at = self._clock()
                self._db.append_audit_event(db, "SECOND_FACTOR_ON", user_id, {})
        if not correct:
            self._guard.failed(address, user_id)
            raise StepUpRequiredError("That code is not right. Enter the one your authenticator app shows now.")
        self._guard.succeeded(address, user_id)
        return self.second_factor(user_id)

    def remove_second_factor(self, user_id: str, password: str, code: str, address: str) -> None:
        self.step_up(user_id, password, code, address)
        self.clear_second_factor(user_id, by="owner")

    def clear_second_factor(self, user_id: str, *, by: str = "operator") -> bool:
        """Forget the authenticator app. The operator's command line uses it when someone has lost theirs."""
        with self._db.session() as db:
            row = db.get(SecondFactorRecord, user_id)
            if row is None:
                return False
            db.delete(row)
            self._end_permissions(db, user_id, "the authenticator app was removed")
            self._db.append_audit_event(db, "SECOND_FACTOR_OFF", user_id, {"by": by})
            return True

    def step_up(self, user_id: str, password: str, code: str, address: str) -> str:
        """Ask again who is there, before something that matters. Returns how the person proved it.

        The password is always needed, and a current code too once an authenticator app is set up.
        """
        if not password:
            raise StepUpRequiredError("Enter your password to continue.")
        self._confirm(user_id, password, address, settled=False)
        with self._db.session() as db:
            row = db.get(SecondFactorRecord, user_id)
            needed = row is not None and row.confirmed_at is not None
            correct = self._use_code(db, row, code) if row is not None and needed else True
        if not correct:
            if code.strip():
                self._guard.failed(address, user_id)
            raise StepUpRequiredError("Enter the current code from your authenticator app. Each code works once.")
        self._guard.succeeded(address, user_id)
        return "password_and_code" if needed else "password"

    # API keys -------------------------------------------------------------------------------------------

    def create_key(
        self, owner: Principal, name: str, scopes: str | Sequence[str], expires_in_days: int | None = None
    ) -> dict[str, Any]:
        """Create a key. The full key is returned once and only its hash is kept."""
        granted = parse_key_scopes(scopes, owner.role)
        if expires_in_days is not None and not 1 <= expires_in_days <= 3650:
            raise InvalidRequestError("A key can last 1 to 3650 days.")
        raw = f"jrv_{secrets.token_urlsafe(32)}"
        now = self._clock()
        record = ApiKeyRecord(
            id=f"key_{uuid.uuid4().hex[:16]}",
            user_id=owner.user_id,
            name=name.strip()[:120],
            key_prefix=raw[:10],
            key_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            scopes=",".join(granted),
            is_revoked=False,
            expires_at=now + timedelta(days=expires_in_days) if expires_in_days else None,
            created_at=now,
        )
        with self._db.session() as db:
            active = db.execute(
                select(func.count(ApiKeyRecord.id)).where(
                    ApiKeyRecord.user_id == owner.user_id, ApiKeyRecord.is_revoked.is_(False)
                )
            ).scalar_one()
            if active >= _MAX_KEYS:
                raise InvalidRequestError(f"You already have {_MAX_KEYS} active keys. Revoke one first.")
            db.add(record)
            self._db.append_audit_event(
                db, "API_KEY_CREATED", owner.user_id, {"key_id": record.id, "scopes": record.scopes}
            )
        return {**self._describe_key(record), "api_key": raw, "prefix": record.key_prefix}

    @staticmethod
    def _describe_key(key: ApiKeyRecord) -> dict[str, Any]:
        return {
            "key_id": key.id,
            "name": key.name,
            "prefix": key.key_prefix,
            "scopes": key.scopes,
            "revoked": key.is_revoked,
            "expires_at": key.expires_at.isoformat() if key.expires_at else None,
            "last_used_at": key.last_used_at.isoformat() if key.last_used_at else None,
            "created_at": key.created_at.isoformat() if key.created_at else None,
        }

    def keys(self, user_id: str) -> list[dict[str, Any]]:
        with self._db.read_session() as db:
            rows = db.execute(
                select(ApiKeyRecord).where(ApiKeyRecord.user_id == user_id).order_by(ApiKeyRecord.created_at.desc())
            ).scalars()
            return [self._describe_key(row) for row in rows]

    def revoke_key(self, user_id: str, key_id: str) -> None:
        with self._db.session() as db:
            key = db.get(ApiKeyRecord, key_id)
            if key is None or key.user_id != user_id:
                raise NotFoundError("API key not found.")
            key.is_revoked = True
            self._db.append_audit_event(db, "API_KEY_REVOKED", user_id, {"key_id": key_id})

    # Preferences and limits -----------------------------------------------------------------------------

    def default_watchlist(self) -> list[str]:
        return list(DEFAULT_WATCHLISTS.get(self._settings.jurisdiction, _OTHER_WATCHLIST))

    def preferences(self, user_id: str) -> dict[str, Any]:
        with self._db.read_session() as db:
            row = db.get(UserPreferenceRecord, user_id)
        if row is None:
            watchlist = self.default_watchlist()
            return {
                "default_instrument": watchlist[0],
                "default_timeframe": "D1",
                "default_risk_pct": 0.01,
                "watchlist": watchlist,
                "settings": {},
            }
        return {
            "default_instrument": row.default_instrument,
            "default_timeframe": row.default_timeframe,
            "default_risk_pct": row.default_risk_pct,
            "watchlist": list(row.watchlist_json),
            "settings": dict(row.settings_json or {}),
        }

    def update_preferences(self, user_id: str, changes: Mapping[str, Any]) -> dict[str, Any]:
        merged = {**self.preferences(user_id), **{k: v for k, v in changes.items() if v is not None}}
        symbols: list[str] = []
        for raw in merged["watchlist"]:
            symbol = get_instrument(str(raw)).symbol
            if symbol not in symbols:
                symbols.append(symbol)
        if len(symbols) > _MAX_WATCHLIST:
            raise InvalidRequestError(f"A watchlist can hold {_MAX_WATCHLIST} instruments.")
        if len(str(merged["settings"])) > 8_000:
            raise InvalidRequestError("The display settings are too large.")
        with self._db.session() as db:
            row = db.get(UserPreferenceRecord, user_id)
            if row is None:
                row = UserPreferenceRecord(user_id=user_id)
                db.add(row)
            row.default_instrument = get_instrument(str(merged["default_instrument"])).symbol
            row.default_timeframe = Timeframe.parse(str(merged["default_timeframe"])).value
            row.default_risk_pct = float(merged["default_risk_pct"])
            row.watchlist_json = symbols
            row.settings_json = dict(merged["settings"])
            row.updated_at = self._clock()
        return self.preferences(user_id)

    def loosened_limits(self, user_id: str, limits: Mapping[str, Any], platform: RiskPolicy) -> list[str]:
        """The limits that a change would make less strict. Making one looser needs the password."""
        before = platform.tightened(self.risk_limits(user_id))
        return before.loosened_by(platform.tightened(validate_limits(limits)))

    def set_risk_limits(
        self, user_id: str, limits: Mapping[str, Any], *, loosened: Sequence[str] = (), reason: str = ""
    ) -> dict[str, float | int]:
        """Replace a user's own limits, and keep the version before. The risk authority applies only those stricter
        than the platform's."""
        checked = validate_limits(limits)
        now = self._clock()
        with self._db.session() as db:
            row = db.get(RiskSettingsRecord, user_id)
            before = dict(row.limits_json) if row is not None else {}
            if row is None:
                row = RiskSettingsRecord(user_id=user_id)
                db.add(row)
            row.limits_json = dict(checked)
            row.updated_at = now
            version = 1 + (
                db.execute(
                    select(func.max(RiskLimitVersionRecord.version)).where(RiskLimitVersionRecord.user_id == user_id)
                ).scalar_one()
                or 0
            )
            db.add(
                RiskLimitVersionRecord(
                    user_id=user_id, version=version, limits_json=dict(checked), loosened_json=list(loosened),
                    reason=reason[:300], created_at=now,
                )
            )  # fmt: skip
            self._db.append_audit_event(
                db,
                "RISK_LIMITS_CHANGED",
                user_id,
                {"version": version, "before": before, "after": checked, "loosened": list(loosened)},
            )
        return checked

    def risk_limits(self, user_id: str) -> dict[str, Any]:
        with self._db.read_session() as db:
            row = db.get(RiskSettingsRecord, user_id)
            return dict(row.limits_json) if row is not None else {}

    def risk_limit_versions(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """Every version of a person's limits, newest first."""
        with self._db.read_session() as db:
            rows = db.execute(
                select(RiskLimitVersionRecord)
                .where(RiskLimitVersionRecord.user_id == user_id)
                .order_by(RiskLimitVersionRecord.version.desc())
                .limit(limit)
            ).scalars()
            return [
                {
                    "version": row.version,
                    "limits": dict(row.limits_json),
                    "loosened": list(row.loosened_json),
                    "reason": row.reason,
                    "created_at": row.created_at.isoformat(),
                }
                for row in rows
            ]

    # Export and deletion --------------------------------------------------------------------------------

    def export(self, user_id: str) -> dict[str, list[dict[str, Any]]]:
        """Everything stored about a person, without password and key hashes."""
        out: dict[str, list[dict[str, Any]]] = {}
        with self._db.read_session() as db:
            tables = [Base.metadata.tables["users"], *owned_tables()]
            for table in tables:
                owner = table.c.id if table.name == "users" else table.c.user_id
                columns = [c for c in table.columns if c.name not in _WITHHELD_COLUMNS]
                rows = db.execute(select(*columns).where(owner == user_id)).mappings()
                out[table.name] = [{k: _plain_value(v) for k, v in row.items()} for row in rows]
        return out

    def delete_account(self, user_id: str, password: str, address: str) -> None:
        """Remove a person's data and files. Their audit events stay, and hold no personal details."""
        self._confirm(user_id, password, address)
        with self._db.session() as db:
            waiting = db.execute(
                select(func.count(OrderIntentRecord.id)).where(
                    OrderIntentRecord.user_id == user_id,
                    OrderIntentRecord.state.in_([state.value for state in OPEN | UNRESOLVED]),
                )
            ).scalar_one()
            if waiting:
                raise ConflictError(
                    f"{waiting} orders at a broker are not finished. Cancel them, or wait for them to end, first. "
                    "Without this account nobody would watch over them."
                )
            files = list(
                db.execute(
                    select(ScreenshotRecord.storage_filename).where(ScreenshotRecord.user_id == user_id)
                ).scalars()
            )
            for table in owned_tables():
                db.execute(delete(table).where(table.c.user_id == user_id))
            db.execute(delete(UserRecord).where(UserRecord.id == user_id))
            self._db.append_audit_event(db, "USER_ACCOUNT_DELETED", user_id, {"files": len(files)})
        # Files go last: a failed transaction must not leave records that point at nothing.
        remove_files(self._settings.storage_dir, files)

    # Administration -------------------------------------------------------------------------------------

    def users(self, limit: int = 500) -> list[dict[str, Any]]:
        with self._db.read_session() as db:
            rows = db.execute(select(UserRecord).order_by(UserRecord.created_at).limit(limit)).scalars()
            return [
                {
                    "user_id": u.id,
                    "email": u.email,
                    "role": u.role,
                    "active": u.is_active,
                    "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
                    "created_at": u.created_at.isoformat() if u.created_at else None,
                }
                for u in rows
            ]

    def update_user(
        self, actor_id: str, user_id: str, *, role: str | None = None, active: bool | None = None
    ) -> dict[str, Any]:
        """Change someone's role or switch their account off. The last administrator cannot be removed."""
        if role is not None and role not in ROLES:
            raise InvalidRequestError(f"Unknown role. Choose from {', '.join(ROLES)}.")
        with self._db.session() as db:
            user = self._user(db, user_id)
            loses_admin = user.role == "admin" and ((role not in (None, "admin")) or active is False)
            if loses_admin:
                others = db.execute(
                    select(func.count(UserRecord.id)).where(
                        UserRecord.role == "admin", UserRecord.is_active.is_(True), UserRecord.id != user_id
                    )
                ).scalar_one()
                if others == 0:
                    raise ConflictError("This is the only administrator. Make someone else one first.")
            if role is not None:
                user.role = role
            if active is not None:
                user.is_active = active
            self._end_sessions(db, user, "an administrator changed the account")
            self._db.append_audit_event(
                db, "USER_UPDATED", actor_id, {"user_id": user_id, "role": user.role, "active": user.is_active}
            )
            return {"user_id": user.id, "role": user.role, "active": user.is_active}

    def user_by_email(self, email: str) -> UserRecord:
        with self._db.read_session() as db:
            user = db.execute(select(UserRecord).where(UserRecord.email == self._email(email))).scalar_one_or_none()
        if user is None:
            raise NotFoundError("No account has this email address.")
        return user

    def set_password(self, user_id: str, new: str) -> None:
        """For the operator's command line, when someone has forgotten theirs."""
        hashed = self._new_hash(new)
        with self._db.session() as db:
            user = self._user(db, user_id)
            user.password_hash = hashed
            self._end_sessions(db, user, "the operator set a new password")
            self._db.append_audit_event(db, "USER_PASSWORD_RESET", user_id, {"by": "operator"})


def _plain_value(value: Any) -> Any:
    """A stored value as JSON can hold it."""
    if isinstance(value, datetime):
        return value.isoformat()
    return format(value, "f") if isinstance(value, Decimal) else value


def remove_files(storage_dir: Path, names: Sequence[str]) -> int:
    removed = 0
    for name in names:
        try:
            safe_join_path(storage_dir, name).unlink(missing_ok=True)
            removed += 1
        except OSError as exc:
            log.warning("file_not_removed", extra={"error": type(exc).__name__})
    return removed
