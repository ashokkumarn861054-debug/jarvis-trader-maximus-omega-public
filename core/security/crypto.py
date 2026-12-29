"""Cryptographic primitives: Argon2id, AES-256-GCM, Ed25519, SHA-256, signed sessions."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core.exceptions import SecurityError

_PASSWORD_HASHER = PasswordHasher(
    time_cost=2,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
)


#: For new passwords. Shorter ones from earlier releases still work until they are changed.
MIN_PASSWORD_LENGTH = 12
#: The words most often found at the core of guessed passwords, plus this application's own names.
_GUESSABLE = frozenset(
    "password passwort passw pass qwerty qwertyuiop asdfgh asdfghjkl zxcvbn letmein welcome admin administrator login "
    "iloveyou monkey dragon football cricket sunshine princess master superman batman trustno changeme default secret "
    "test user guest root abc abcdef abcdefgh jarvis jarvistrader apex quantum apexquantum trader trading omega "
    "maximus nifty sensex india money stock stocks invest".split()
)


def password_problem(password: str, email: str = "") -> str | None:
    """Why a new password is too easy to guess, or ``None`` when it is acceptable."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Use at least {MIN_PASSWORD_LENGTH} characters. A few unrelated words work well."
    lower = password.lower()
    swaps = str.maketrans("@$0134578", "asoleastb")
    # "P@ssw0rd!2026" is "password" to an attacker, so common swaps and added digits do not count.
    cores = {
        "".join(c for c in text if c.isalpha())
        for text in (lower, lower.translate(swaps), lower.rstrip("0123456789!?.#*-_").translate(swaps))
    }
    if len(set(password)) < 5:
        return "This password repeats a few characters. Use a few unrelated words instead."
    if cores & _GUESSABLE or "" in cores:
        return "This password is one of the first that attackers try. Use a few unrelated words instead."
    name = email.split("@")[0].lower()
    if len(name) >= 4 and name in lower:
        return "Do not use your email address in the password."
    return None


def hash_password(password: str) -> str:
    """Hash a password using Argon2id."""
    if len(password) < 8:
        raise SecurityError("Password must be at least 8 characters long.", code="WEAK_PASSWORD")
    if len(password) > 1024:
        raise SecurityError("Password is too long.", code="WEAK_PASSWORD")
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a password against an Argon2id hash."""
    try:
        return bool(_PASSWORD_HASHER.verify(password_hash, password))
    except (VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    """True when a stored hash was made with weaker settings than today's."""
    return _PASSWORD_HASHER.check_needs_rehash(password_hash)


#: Checked when an account does not exist, so that a missing account takes as long to refuse as a wrong password.
DUMMY_PASSWORD_HASH = _PASSWORD_HASHER.hash("no account has this password")


def sha256_bytes(data: bytes) -> str:
    """Return hex SHA-256 digest of bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Return hex SHA-256 digest of a file streamed in 64KB chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def encrypt_aes_256_gcm(plaintext: bytes, key: bytes, aad: bytes = b"") -> bytes:
    """Encrypt bytes with AES-256-GCM; returns 12-byte nonce + ciphertext+tag."""
    if len(key) != 32:
        raise SecurityError("AES-256-GCM requires a 32-byte key.")
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad or None)
    return nonce + ciphertext


def decrypt_aes_256_gcm(blob: bytes, key: bytes, aad: bytes = b"") -> bytes:
    """Decrypt AES-256-GCM blob produced by encrypt_aes_256_gcm."""
    if len(key) != 32 or len(blob) < 28:
        raise SecurityError("Invalid AES-256-GCM payload or key.")
    nonce, ciphertext = blob[:12], blob[12:]
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, aad or None)
    except Exception as exc:
        raise SecurityError("AES-256-GCM authentication failed.") from exc


def generate_ed25519_keypair() -> tuple[bytes, bytes]:
    """Generate PEM-encoded Ed25519 (private_pem, public_pem)."""
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


def sign_ed25519(data: bytes, private_key_pem: bytes) -> bytes:
    """Create a 64-byte Ed25519 signature over data."""
    loaded = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(loaded, Ed25519PrivateKey):
        raise SecurityError("Expected Ed25519 private key.")
    return loaded.sign(data)


def verify_ed25519(data: bytes, signature: bytes, public_key_pem: bytes) -> bool:
    """Verify an Ed25519 signature."""
    loaded = serialization.load_pem_public_key(public_key_pem)
    if not isinstance(loaded, Ed25519PublicKey):
        return False
    try:
        loaded.verify(signature, data)
        return True
    except InvalidSignature:
        return False


def create_signed_token(payload: dict[str, Any], secret_key: str, ttl_minutes: int = 480) -> str:
    """Create an HMAC-SHA256 signed expiring token (URL-safe base64)."""
    now = datetime.now(UTC)
    body = {
        **payload,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl_minutes)).timestamp()),
    }
    encoded = base64.urlsafe_b64encode(json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")).decode(
        "ascii"
    )
    sig = hmac.new(secret_key.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{sig}"


def verify_signed_token(token: str, secret_key: str) -> dict[str, Any]:
    """Verify an HMAC-SHA256 signed token and enforce expiration."""
    if "." not in token or not token.isascii() or len(token) > 8192:
        raise SecurityError("Malformed authentication token.", code="INVALID_TOKEN")
    encoded, provided_sig = token.rsplit(".", 1)
    expected_sig = hmac.new(secret_key.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise SecurityError("Invalid authentication token signature.", code="INVALID_TOKEN")
    try:
        raw = base64.urlsafe_b64decode(encoded.encode("ascii"))
        payload: dict[str, Any] = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise SecurityError("Corrupted token payload.", code="INVALID_TOKEN") from exc
    if not isinstance(payload, dict):
        raise SecurityError("Corrupted token payload.", code="INVALID_TOKEN")

    exp = payload.get("exp")
    if not isinstance(exp, int) or exp < int(datetime.now(UTC).timestamp()):
        raise SecurityError("Authentication token has expired.", code="TOKEN_EXPIRED")
    return payload
