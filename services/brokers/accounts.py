"""A person's accounts at brokers: connecting, signing in, checking which system an account is on, and disconnecting.

Keys and tokens are stored encrypted, each tied to its account, and never leave the server again. The broker itself
has to show which system a key works on; what the person chose is only compared with that. Whether an account may trade
is not decided here, and no function in this file places an order.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.configuration.settings import Settings
from core.contracts.broker import BrokerProfile, Environment
from core.exceptions import (
    BrokerRejectedError,
    BrokerSignInError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    SecurityError,
)
from core.observability import get_logger
from core.security.crypto import create_signed_token, decrypt_aes_256_gcm, encrypt_aes_256_gcm, verify_signed_token
from infrastructure.database.models import BrokerAccountRecord, OrderIntentRecord
from infrastructure.database.session import DatabaseManager
from services.brokers.adapter import BrokerAdapter
from services.brokers.catalog import adapter_entry, broker_info, make_adapter
from services.brokers.permits import PermitOffice
from services.execution.gateway.states import OPEN, UNRESOLVED

log = get_logger(__name__)

CONNECTED, SIGN_IN_NEEDED, DISCONNECTED = "connected", "sign_in_needed", "disconnected"
MAX_ACCOUNTS = 10
_SIGN_IN_MINUTES = 15
_STATE_USE = "broker-sign-in"


class BrokerAccounts:
    def __init__(
        self,
        db: DatabaseManager,
        settings: Settings,
        clock: Callable[[], datetime],
        office: PermitOffice,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._office = office
        #: Tests pass a client that answers from labelled fixtures. The application never does.
        self._client = client
        self._adapters: dict[str, tuple[str, BrokerAdapter]] = {}
        self._lock = threading.Lock()

    # Credentials ----------------------------------------------------------------------------------------

    @staticmethod
    def _label(account_id: str) -> bytes:
        """Ties encrypted keys to their account, so a copied row cannot be read."""
        return f"broker:{account_id}".encode()

    def _seal(self, account_id: str, credentials: Mapping[str, str]) -> bytes:
        body = json.dumps(dict(credentials), sort_keys=True).encode()
        return encrypt_aes_256_gcm(body, self._settings.encryption_key, self._label(account_id))

    def _open(self, row: BrokerAccountRecord) -> dict[str, str]:
        if row.credentials_blob is None:
            raise BrokerSignInError("This account has no keys any more. Connect it again.")
        raw = decrypt_aes_256_gcm(row.credentials_blob, self._settings.encryption_key, self._label(row.id))
        return {str(k): str(v) for k, v in json.loads(raw).items()}

    def _hash(self, broker: str, number: str) -> str:
        key = self._settings.secret_key.encode()
        return hmac.new(key, f"broker-account:{broker}:{number}".encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def _checked_fields(given: Mapping[str, str], names: tuple[str, ...]) -> dict[str, str]:
        out = {}
        for name in names:
            value = str(given.get(name, "")).strip()
            if not value or len(value) > 4_000 or not value.isascii() or any(c.isspace() for c in value):
                raise InvalidRequestError(f"Enter a valid {name.replace('_', ' ')}, without spaces.")
            out[name] = value
        if extra := set(given) - set(names):
            raise InvalidRequestError(f"This broker does not use: {', '.join(sorted(str(e)[:40] for e in extra))}.")
        return out

    # Reading --------------------------------------------------------------------------------------------

    @staticmethod
    def row(db: Session, user_id: str, account_id: str, *, lock: bool = False) -> BrokerAccountRecord:
        """One of the person's own accounts. Someone else's looks exactly like one that does not exist."""
        query = select(BrokerAccountRecord).where(
            BrokerAccountRecord.id == account_id, BrokerAccountRecord.user_id == user_id
        )
        found = db.execute(query.with_for_update() if lock else query).scalar_one_or_none()
        if found is None or found.status == DISCONNECTED:
            raise NotFoundError("There is no such broker account.")
        return found

    def get(self, user_id: str, account_id: str) -> BrokerAccountRecord:
        with self._db.read_session() as db:
            return self.row(db, user_id, account_id)

    @staticmethod
    def rows(db: Session, user_id: str) -> list[BrokerAccountRecord]:
        """Every account of a person that was not disconnected, oldest first."""
        return list(
            db.execute(
                select(BrokerAccountRecord)
                .where(BrokerAccountRecord.user_id == user_id, BrokerAccountRecord.status != DISCONNECTED)
                .order_by(BrokerAccountRecord.created_at, BrokerAccountRecord.id)
            ).scalars()
        )

    def connected(self) -> list[BrokerAccountRecord]:
        """Every account that has a working sign-in, for the background check."""
        with self._db.read_session() as db:
            return list(
                db.execute(
                    select(BrokerAccountRecord)
                    .where(BrokerAccountRecord.status == CONNECTED)
                    .order_by(BrokerAccountRecord.id)
                ).scalars()
            )

    # Adapters -------------------------------------------------------------------------------------------

    @contextmanager
    def using(self, row: BrokerAccountRecord) -> Iterator[BrokerAdapter]:
        """The adapter for an account. A sign-in that the broker no longer accepts is noted on the account."""
        if row.token_expires_at is not None and row.token_expires_at <= self._clock():
            self.needs_sign_in(row, "The sign-in has ended, as it does every night.")
            raise BrokerSignInError(f"The sign-in to {broker_info(row.broker).title} has ended. Sign in again.")
        if row.status != CONNECTED:
            raise BrokerSignInError(f"Sign in to {broker_info(row.broker).title} first.")
        try:
            yield self._adapter(row)
        except BrokerSignInError as exc:
            self.needs_sign_in(row, exc.message)
            raise

    def _adapter(self, row: BrokerAccountRecord) -> BrokerAdapter:
        """One adapter for each account and set of keys, so that its request limits are really kept."""
        with self._lock:
            present = self._adapters.get(row.id)
            if present is not None and present[0] == row.credentials_id:
                return present[1]
            made = make_adapter(
                row.broker, Environment(row.environment), row.id, self._open(row), self._office, self._client
            )
            self._adapters[row.id] = (row.credentials_id, made)
        if present is not None:
            self._close(present[1])
        return made

    def _close(self, adapter: BrokerAdapter) -> None:
        if self._client is None:
            adapter.close()

    def _forget(self, account_id: str) -> None:
        with self._lock:
            present = self._adapters.pop(account_id, None)
        if present is not None:
            self._close(present[1])

    def close(self) -> None:
        with self._lock:
            adapters, self._adapters = [a for _, a in self._adapters.values()], {}
        for adapter in adapters:
            self._close(adapter)

    def needs_sign_in(self, row: BrokerAccountRecord, detail: str) -> None:
        with self._db.session() as db:
            found = db.get(BrokerAccountRecord, row.id)
            # Someone may have signed in again in the meantime. Their new sign-in stays.
            if found is None or found.credentials_id != row.credentials_id or found.status != CONNECTED:
                return
            found.status, found.status_detail, found.updated_at = SIGN_IN_NEEDED, detail, self._clock()
            self._db.append_audit_event(db, "BROKER_SIGN_IN_ENDED", found.user_id, {"account_id": found.id})

    # Connecting -----------------------------------------------------------------------------------------

    def connect(
        self, user_id: str, broker: str, environment: Environment, credentials: Mapping[str, str], label: str = ""
    ) -> BrokerAccountRecord:
        """Add an account. With keys that work at once, the broker is asked who they belong to before saving them."""
        info, entry = broker_info(broker), adapter_entry(broker, environment)
        fields = self._checked_fields(credentials, tuple(f.name for f in entry.fields))
        now, account_id = self._clock(), f"brk_{uuid.uuid4().hex[:18]}"
        row = BrokerAccountRecord(
            id=account_id,
            user_id=user_id,
            broker=info.id,
            environment=environment.value,
            label=(label.strip() or f"{info.title} {environment.value}")[:80],
            credentials_blob=self._seal(account_id, fields),
            credentials_id=secrets.token_hex(12),
            status=SIGN_IN_NEEDED,
            status_detail=f"Sign in on {info.title}'s page to finish.",
            created_at=now,
            updated_at=now,
        )
        if entry.sign_in is None:
            self._identify(row, make_adapter(info.id, environment, account_id, fields, self._office, self._client))
        with self._db.session() as db:
            count = db.execute(
                select(func.count(BrokerAccountRecord.id)).where(
                    BrokerAccountRecord.user_id == user_id, BrokerAccountRecord.status != DISCONNECTED
                )
            ).scalar_one()
            if count >= MAX_ACCOUNTS:
                raise InvalidRequestError(f"You can connect {MAX_ACCOUNTS} accounts. Disconnect one first.")
            self._refuse_twin(db, row)
            db.add(row)
            db.flush()
            self._db.append_audit_event(
                db,
                "BROKER_ACCOUNT_ADDED",
                user_id,
                {"account_id": row.id, "broker": row.broker, "environment": row.environment, "status": row.status},
            )
        return row

    def _identify(self, row: BrokerAccountRecord, adapter: BrokerAdapter) -> BrokerProfile:
        """Ask the broker who the keys belong to and which system they work on, and note its answer."""
        try:
            profile = adapter.profile()
        finally:
            self._close(adapter)
        if profile.environment.value != row.environment:
            raise BrokerRejectedError(
                f"These keys are for a {profile.environment.value} account, and you chose {row.environment}."
            )
        number_hash = self._hash(row.broker, profile.account_number)
        if row.account_hash and row.account_hash != number_hash:
            raise ConflictError("This sign-in belongs to another account. Connect it as a new one.")
        now = self._clock()
        row.account_hash = number_hash
        # A sandbox without account numbers calls every account "sandbox".
        has_number = len(profile.account_number) > 5 and any(c.isdigit() for c in profile.account_number)
        row.account_hint = f"…{profile.account_number[-4:]}" if has_number else ""
        row.currency = profile.currency
        row.status, row.status_detail = CONNECTED, ""
        row.verified_at, row.verified_by, row.updated_at = now, profile.evidence, now
        row.profile_json = {
            "active": profile.active,
            "exchanges": sorted(profile.exchanges),
            "products": sorted(profile.products),
            "order_types": sorted(profile.order_types),
        }
        return profile

    @staticmethod
    def _refuse_twin(db: Session, row: BrokerAccountRecord) -> None:
        if not row.account_hash or row.account_hint == "":
            return
        twin = db.execute(
            select(BrokerAccountRecord.id).where(
                BrokerAccountRecord.user_id == row.user_id,
                BrokerAccountRecord.broker == row.broker,
                BrokerAccountRecord.environment == row.environment,
                BrokerAccountRecord.account_hash == row.account_hash,
                BrokerAccountRecord.status != DISCONNECTED,
                BrokerAccountRecord.id != row.id,
            )
        ).first()
        if twin is not None:
            raise ConflictError("This account is already connected.")

    # Signing in on the broker's page --------------------------------------------------------------------

    def begin_sign_in(self, user_id: str, account_id: str, redirect_uri: str) -> str:
        """The address of the broker's sign-in page. ``state`` ties the answer to this person and account."""
        row = self.get(user_id, account_id)
        entry = adapter_entry(row.broker, Environment(row.environment))
        if entry.sign_in is None:
            raise InvalidRequestError("This account uses fixed keys, so there is no page to sign in on.")
        state = create_signed_token(
            {"use": _STATE_USE, "sub": user_id, "acc": account_id, "cid": row.credentials_id, "to": redirect_uri},
            self._settings.secret_key,
            _SIGN_IN_MINUTES,
        )
        return entry.sign_in.address(self._open(row), redirect_uri, state)

    def finish_sign_in(self, user_id: str, state: str, answer: Mapping[str, str]) -> BrokerAccountRecord:
        """Turn the broker's answer into a token, and check that it is for the same account as before."""
        try:
            claim = verify_signed_token(state, self._settings.secret_key)
        except SecurityError:
            raise InvalidRequestError("This sign-in took too long or was not started here. Start again.") from None
        if claim.get("use") != _STATE_USE or claim.get("sub") != user_id:
            raise InvalidRequestError("This sign-in was started by someone else. Start again.")
        row = self.get(user_id, str(claim.get("acc", "")))
        if claim.get("cid") != row.credentials_id:
            raise ConflictError("This sign-in was already used. Start again if you need to.")
        entry = adapter_entry(row.broker, Environment(row.environment))
        if entry.sign_in is None or entry.transport is None:
            raise InvalidRequestError("This account uses fixed keys, so there is no page to sign in on.")
        credentials = self._open(row)
        http = entry.transport(self._client, (credentials.get("api_secret", ""),))
        try:
            given = entry.sign_in.finish(http, credentials, str(claim.get("to", "")), answer, self._clock())
        finally:
            if self._client is None:
                http.close()
        expires = datetime.fromisoformat(given.pop("expires_at"))
        credentials |= given
        adapter = make_adapter(
            row.broker, Environment(row.environment), row.id, credentials, self._office, self._client
        )
        self._identify(row, adapter)
        with self._db.session() as db:
            found = self.row(db, user_id, row.id, lock=True)
            if found.credentials_id != claim.get("cid"):
                raise ConflictError("Someone signed in to this account at the same moment. Look at it again.")
            self._refuse_twin(db, row)
            for name in (
                "account_hash", "account_hint", "currency", "status", "status_detail", "verified_at", "verified_by",
                "updated_at", "profile_json",
            ):  # fmt: skip
                setattr(found, name, getattr(row, name))
            found.credentials_blob = self._seal(row.id, credentials)
            # A new sign-in is a new identity: whatever was authorized for the last one has ended.
            found.credentials_id = secrets.token_hex(12)
            found.token_expires_at = expires
            self._db.append_audit_event(
                db, "BROKER_SIGNED_IN", user_id, {"account_id": found.id, "expires_at": expires.isoformat()}
            )
        self._forget(row.id)
        return found

    # Leaving --------------------------------------------------------------------------------------------

    @staticmethod
    def unfinished_orders(db: Session, user_id: str, account_id: str | None = None) -> int:
        query = select(func.count(OrderIntentRecord.id)).where(
            OrderIntentRecord.user_id == user_id, OrderIntentRecord.state.in_([s.value for s in OPEN | UNRESOLVED])
        )
        if account_id is not None:
            query = query.where(OrderIntentRecord.account_id == account_id)
        return int(db.execute(query).scalar_one())

    def disconnect(self, user_id: str, account_id: str) -> None:
        """Forget an account's keys. Its order history stays. Nothing changes at the broker."""
        with self._db.session() as db:
            row = self.row(db, user_id, account_id, lock=True)
            waiting = self.unfinished_orders(db, user_id, account_id)
            if waiting:
                raise ConflictError(
                    f"{waiting} orders at this broker are not finished. Cancel them, or wait for them to end, first."
                )
            row.status, row.status_detail = DISCONNECTED, "Disconnected by you."
            row.credentials_blob, row.credentials_id = None, secrets.token_hex(12)
            row.token_expires_at, row.updated_at = None, self._clock()
            row.balances_json, row.holdings_json, row.baseline_json = {}, [], {}
            self._db.append_audit_event(db, "BROKER_ACCOUNT_REMOVED", user_id, {"account_id": account_id})
        self._forget(account_id)
