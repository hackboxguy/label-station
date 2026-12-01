import asyncio
import base64
import importlib.machinery
import importlib.util
import socket
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from label_station.api import create_app
from label_station.auth import (
    Authenticator, AuthUnavailable, RateLimiter, SessionSigner, SocketVerifier, StaticVerifier, parse_basic,
)
from label_station.config import AuthConfig

ROOT = Path(__file__).resolve().parents[1]


def basic(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


# -- building blocks --------------------------------------------------------------------
def test_session_tokens(tmp_path):
    signer = SessionSigner.from_file(tmp_path / "session.key")
    assert (tmp_path / "session.key").stat().st_mode & 0o777 == 0o600
    token = signer.make("pi", 1)
    assert signer.user(token) == "pi"
    assert SessionSigner.from_file(tmp_path / "session.key").user(token) == "pi"  # same secret
    assert SessionSigner(b"other").user(token) is None  # wrong secret
    forged = base64.urlsafe_b64encode(base64.urlsafe_b64decode(token).replace(b"pi|", b"root|")).decode()
    assert signer.user(forged) is None
    assert signer.user(signer.make("pi", -1)) is None  # expired
    assert signer.user("garbage") is None and signer.user(None) is None


def test_rate_limiter():
    rl = RateLimiter(limit=3, window=60, block=60)
    for _ in range(2):
        rl.failure("1.2.3.4")
    assert rl.blocked_for("1.2.3.4") == 0
    rl.failure("1.2.3.4")
    assert rl.blocked_for("1.2.3.4") > 0
    assert rl.blocked_for("5.6.7.8") == 0


def test_parse_basic():
    assert parse_basic(basic("pi", "a:b")["Authorization"]) == ("pi", "a:b")
    assert parse_basic("Bearer x") is None and parse_basic("Basic !!!") is None and parse_basic(None) is None


def test_authenticator_allowed_users_and_cache():
    calls = []

    class Counting(StaticVerifier):
        def verify(self, user, password):
            calls.append(user)
            return super().verify(user, password)

    auth = Authenticator(Counting({"pi": "pw", "bob": "pw"}), ["pi"])
    assert not auth.check("bob", "pw")  # valid account, but not allowed
    assert auth.check("pi", "pw") and auth.check("pi", "pw")
    assert calls == ["pi"]  # second check came from the cache
    assert not auth.check("pi", "wrong")


def test_socket_verifier(tmp_path):
    path = str(tmp_path / "auth.sock")
    received = []
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen()

    def serve():
        for _ in range(2):
            conn, _ = srv.accept()
            data = b""
            while chunk := conn.recv(64):
                data += chunk
            received.append(data)
            conn.sendall(b"OK\n" if data == b"pi\nsecret\n" else b"FAIL\n")
            conn.close()

    threading.Thread(target=serve, daemon=True).start()
    v = SocketVerifier(path, timeout=2)
    assert v.verify("pi", "secret")
    assert not v.verify("pi", "nope")
    assert not v.verify("Bad User", "x")  # never sent
    assert received == [b"pi\nsecret\n", b"pi\nnope\n"]
    srv.close()
    with pytest.raises(AuthUnavailable):
        SocketVerifier(str(tmp_path / "missing.sock")).verify("pi", "x")


# -- the web app with login enabled ---------------------------------------------------------
@pytest.fixture
def secured(config):
    cfg = replace(config, auth=AuthConfig(enabled=True, users=["pi"]))
    return TestClient(create_app(cfg, verifier=StaticVerifier({"pi": "raspberry", "bob": "x"})), follow_redirects=False)


def test_login_flow(secured):
    c = secured
    # not logged in: pages redirect to the login page, the API answers 401
    r = c.get("/?t=text")
    assert r.status_code == 303 and r.headers["location"] == "/login.html?next=/%3Ft%3Dtext"
    assert c.get("/api/printers").status_code == 401
    assert c.get("/icons/wifi.svg").status_code == 303
    # public: login page, its stylesheet, health
    assert c.get("/login.html").status_code == 200
    assert c.get("/style.css").status_code == 200
    assert c.get("/api/health").status_code == 200

    assert c.post("/api/login", json={"user": "pi", "password": "wrong"}).status_code == 401
    assert c.post("/api/login", json={"user": "bob", "password": "x"}).status_code == 401  # not allowed
    r = c.post("/api/login", json={"user": "pi", "password": "raspberry"})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Max-Age=2592000" in cookie

    assert c.get("/api/me").json() == {"user": "pi", "auth": True}
    assert c.get("/api/printers").status_code == 200
    assert c.get("/").status_code == 200

    c.post("/api/logout")
    assert c.get("/api/printers").status_code == 401


def test_basic_auth_for_scripts(secured):
    c = secured
    assert c.get("/api/printers", headers=basic("pi", "raspberry")).status_code == 200
    r = c.get("/api/printers", headers=basic("pi", "wrong"))
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Basic")
    r = c.post("/api/preview", json={"template": "text", "data": {"text": "Hi"}}, headers=basic("pi", "raspberry"))
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"


def test_login_rate_limit(secured):
    for _ in range(5):
        assert secured.post("/api/login", json={"user": "pi", "password": "nope"}).status_code == 401
    r = secured.post("/api/login", json={"user": "pi", "password": "raspberry"})
    assert r.status_code == 429 and "Too many" in r.json()["detail"]


def test_login_disabled_by_default(config):
    c = TestClient(create_app(config))
    assert c.get("/api/printers").status_code == 200
    assert c.get("/api/me").json() == {"user": None, "auth": False}


def test_auth_helper_unavailable(config):
    cfg = replace(config, auth=AuthConfig(enabled=True, users=["pi"], socket="/nonexistent/auth.sock"))
    c = TestClient(create_app(cfg))
    r = c.post("/api/login", json={"user": "pi", "password": "x"})
    assert r.status_code == 503 and "unavailable" in r.json()["detail"]


# -- helper, redirect, config ----------------------------------------------------------------
def load_helper():
    path = str(ROOT / "deploy" / "label-station-auth")
    loader = importlib.machinery.SourceFileLoader("label_station_auth_helper", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    "data,expected",
    [
        (b"pi\nsecret\n", ("pi", "secret")),
        (b"pi\nwith spaces & :colons\n", ("pi", "with spaces & :colons")),
        (b"root\nsecret\n", None),
        (b"../etc\nx\n", None),
        (b"pi\n\n", None),
        (b"pi", None),
        (b"\xff\xfe", None),
    ],
)
def test_helper_request_parsing(data, expected):
    assert load_helper().parse_request(data) == expected


def test_redirect_app():
    from label_station.server import redirect_app

    sent = []

    async def send(msg):
        sent.append(msg)

    scope = {"type": "http", "path": "/history", "query_string": b"x=1", "headers": [(b"host", b"pi4-label-station.local")]}
    asyncio.run(redirect_app(443)(scope, None, send))
    assert sent[0]["status"] == 308
    assert dict(sent[0]["headers"])[b"location"] == b"https://pi4-label-station.local/history?x=1"
    sent.clear()
    scope["headers"] = [(b"host", b"192.168.1.5:80")]
    asyncio.run(redirect_app(8443)(scope, None, send))
    assert dict(sent[0]["headers"])[b"location"] == b"https://192.168.1.5:8443/history?x=1"


def test_config_auth_and_tls(tmp_path):
    from label_station.config import load_config

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "auth:\n  enabled: true\n  users: [pi]\n"
        "tls:\n  cert: /etc/label-station/tls/cert.pem\n  key: /etc/label-station/tls/key.pem\n"
    )
    cfg = load_config(cfg_file)
    assert cfg.auth.enabled and cfg.auth.users == ["pi"] and cfg.auth.session_days == 30
    assert cfg.tls.https_port == 443 and cfg.tls.cert.endswith("cert.pem")
    assert load_config(None).auth.enabled is False
