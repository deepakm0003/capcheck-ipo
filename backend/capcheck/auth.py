"""Sign-in, sessions and roles.

Users live in a JSON file outside the repository (CAPCHECK_USERS_FILE), with scrypt password
hashes; nothing here stores or logs a password. A session is a short-lived token signed with
HMAC-SHA256, kept in an HttpOnly, SameSite=Strict cookie. Every request re-reads the user, so
removing a user or changing a role takes effect at once.

Roles follow the maker-checker split:
  maker    prepares an IPO: uploads, extraction, field review, analyst inputs, submission
  checker  reviews a submission and approves or returns it; cannot change evidence
  admin    reads everything, including the audit log; cannot prepare or approve

Add a user:  python -m capcheck.auth add-user NAME ROLE   (asks for the password twice)
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,62}[a-z0-9]$")
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}
MIN_PASSWORD_LENGTH = 12


class Role(StrEnum):
    MAKER = "maker"
    CHECKER = "checker"
    ADMIN = "admin"


@dataclass(frozen=True)
class User:
    name: str
    role: Role


# --- passwords --------------------------------------------------------------------------


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        actual = hashlib.scrypt(password.encode("utf-8"), salt=_unb64(salt), dklen=32, n=int(n), r=int(r), p=int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, _unb64(digest))


# Checked when the user does not exist, so a wrong name takes as long as a wrong password.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


# --- users ------------------------------------------------------------------------------


class UserDirectory:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _load(self) -> dict[str, dict]:
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return {u["name"]: u for u in data.get("users", [])}

    def get(self, name: str) -> User | None:
        u = self._load().get(name)
        return User(u["name"], Role(u["role"])) if u else None

    def authenticate(self, name: str, password: str) -> User | None:
        u = self._load().get(name)
        ok = verify_password(password, u["password_hash"] if u else _DUMMY_HASH)
        return User(u["name"], Role(u["role"])) if (u and ok) else None

    def add(self, name: str, role: Role, password: str) -> User:
        if not NAME_RE.match(name):
            raise ValueError("names are 3-64 characters: lower-case letters, digits, dot, dash, underscore")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"passwords need at least {MIN_PASSWORD_LENGTH} characters")
        users = self._load()
        users[name] = {"name": name, "role": Role(role).value, "password_hash": hash_password(password)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"users": list(users.values())}, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        return User(name, Role(role))


# --- session tokens ---------------------------------------------------------------------


def issue_token(user: User, secret: bytes, ttl_s: int, now: float | None = None) -> str:
    now = time.time() if now is None else now
    body = {"sub": user.name, "role": user.role.value, "iat": int(now), "exp": int(now + ttl_s),
            "jti": secrets.token_hex(8)}
    payload = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _b64(hmac.new(secret, payload.encode("ascii"), hashlib.sha256).digest())
    return f"{payload}.{sig}"


def read_token(token: str, secret: bytes, now: float | None = None) -> tuple[str, str] | None:
    """Returns (name, role) for a valid, unexpired token, else None."""
    try:
        payload, sig = token.split(".")
        expected = _b64(hmac.new(secret, payload.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        body = json.loads(_unb64(payload))
    except (ValueError, UnicodeError):
        return None
    if (time.time() if now is None else now) >= body.get("exp", 0):
        return None
    return body.get("sub"), body.get("role")


# --- brute-force protection -------------------------------------------------------------


class LoginThrottle:
    """Locks a user name after too many failed sign-ins in a window. In memory: one API
    process per deployment in this prototype; a shared store (Redis) for more."""

    def __init__(self, max_failures: int = 5, window_s: int = 900):
        self.max_failures, self.window_s = max_failures, window_s
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> list[float]:
        return [t for t in self._failures.get(key, []) if now - t < self.window_s]

    def locked(self, key: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            return len(self._recent(key, now)) >= self.max_failures

    def failed(self, key: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            self._failures[key] = [*self._recent(key, now), now]

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


# --- CLI --------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    from capcheck.config import get_settings

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3 or args[0] != "add-user" or args[2] not in {r.value for r in Role}:
        print("usage: python -m capcheck.auth add-user NAME maker|checker|admin", file=sys.stderr)
        return 2
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Repeat: "):
        print("passwords differ", file=sys.stderr)
        return 1
    try:
        user = UserDirectory(get_settings().users_file).add(args[1], Role(args[2]), password)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"saved {user.name} ({user.role.value}) to {get_settings().users_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
