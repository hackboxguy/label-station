"""Web login with the Pi's own user accounts.

The web service runs unprivileged and can't (and shouldn't) read /etc/shadow. Passwords are
checked by a tiny root-owned helper (deploy/label-station-auth, PAM) behind a systemd socket
that only the service user may connect to. Sessions are HMAC-signed cookies; scripts can use
HTTP Basic auth with the same credentials.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import socket
import threading
import time
from pathlib import Path

USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
COOKIE = "ls_session"


class AuthUnavailable(Exception):
    """The password check itself failed (helper not running, timeout)."""


# -- password verifiers -----------------------------------------------------------------
class SocketVerifier:
    """Asks the root-owned PAM helper: sends "user\\npassword\\n", reads "OK" or "FAIL"."""

    def __init__(self, path: str, timeout: float = 10.0):
        self.path = path
        self.timeout = timeout

    def verify(self, user: str, password: str) -> bool:
        if not USER_RE.match(user) or "\n" in password or len(password) > 512:
            return False
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(self.timeout)
                s.connect(self.path)
                s.sendall(f"{user}\n{password}\n".encode())
                s.shutdown(socket.SHUT_WR)
                reply = b""
                while chunk := s.recv(64):
                    reply += chunk
        except OSError as exc:
            raise AuthUnavailable(f"password check unavailable ({exc.strerror or exc})") from None
        return reply.strip() == b"OK"


class StaticVerifier:
    """For tests and development: fixed user -> password."""

    def __init__(self, users: dict[str, str]):
        self.users = users

    def verify(self, user: str, password: str) -> bool:
        expected = self.users.get(user)
        return expected is not None and hmac.compare_digest(expected, password)


# -- sessions ---------------------------------------------------------------------------
class SessionSigner:
    def __init__(self, secret: bytes):
        self.secret = secret

    @classmethod
    def from_file(cls, path: Path) -> "SessionSigner":
        """Secret kept in the data dir (0600), created on first use; delete it to log everyone out."""
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(secrets.token_bytes(32))
        return cls(path.read_bytes())

    def _sig(self, payload: str) -> str:
        return hmac.new(self.secret, payload.encode(), hashlib.sha256).hexdigest()

    def make(self, user: str, days: int) -> str:
        payload = f"{user}|{int(time.time() + days * 86400)}"
        token = f"{payload}|{self._sig(payload)}"
        return base64.urlsafe_b64encode(token.encode()).decode()

    def user(self, token: str | None) -> str | None:
        """The user a valid, unexpired token belongs to; None otherwise."""
        if not token:
            return None
        try:
            user, expires, sig = base64.urlsafe_b64decode(token.encode()).decode().split("|")
        except (ValueError, UnicodeDecodeError):
            return None
        if not hmac.compare_digest(sig, self._sig(f"{user}|{expires}")) or int(expires) < time.time():
            return None
        return user


# -- brute-force protection ------------------------------------------------------------
class RateLimiter:
    """After `limit` failures within `window` seconds, refuse a client for `block` seconds."""

    def __init__(self, limit: int = 5, window: float = 600, block: float = 300):
        self.limit, self.window, self.block = limit, window, block
        self._fails: dict[str, list[float]] = {}
        self._blocked: dict[str, float] = {}
        self._lock = threading.Lock()

    def blocked_for(self, client: str) -> float:
        with self._lock:
            until = self._blocked.get(client, 0)
            return max(0.0, until - time.time())

    def failure(self, client: str) -> None:
        now = time.time()
        with self._lock:
            fails = [t for t in self._fails.get(client, []) if now - t < self.window] + [now]
            self._fails[client] = fails
            if len(fails) >= self.limit:
                self._blocked[client] = now + self.block
                self._fails[client] = []

    def success(self, client: str) -> None:
        with self._lock:
            self._fails.pop(client, None)


class Authenticator:
    """Checks credentials (allowed users only), with a short cache for HTTP Basic clients."""

    def __init__(self, verifier, users: list[str], cache_seconds: float = 300):
        self.verifier = verifier
        self.users = set(users)
        self.cache_seconds = cache_seconds
        self._cache: dict[str, float] = {}
        self._lock = threading.Lock()

    def check(self, user: str, password: str) -> bool:
        if user not in self.users:
            return False
        key = hashlib.sha256(f"{user}\0{password}".encode()).hexdigest()
        with self._lock:
            if self._cache.get(key, 0) > time.time():
                return True
        ok = self.verifier.verify(user, password)
        if ok:
            with self._lock:
                self._cache[key] = time.time() + self.cache_seconds
        return ok


def parse_basic(header: str | None) -> tuple[str, str] | None:
    if not header or not header.lower().startswith("basic "):
        return None
    try:
        user, _, password = base64.b64decode(header[6:].strip()).decode().partition(":")
    except (ValueError, UnicodeDecodeError):
        return None
    return (user, password) if user else None
