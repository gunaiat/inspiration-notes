"""Exercise real request handling, persistence and authentication boundaries."""

import hashlib
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app import auth

REAL_SEND_CODE = auth._send_code


@pytest.fixture
def auth_setup(monkeypatch, tmp_path):
    path = tmp_path / "auth.sqlite3"
    monkeypatch.setenv("INSPIRATION_NOTES_DB_PATH", str(path))
    monkeypatch.setenv("INSPIRATION_AUTH_SECRET", "local-test-secret")
    sent = []
    monkeypatch.setattr(auth, "_send_code", lambda email, code: sent.append((email, code)))
    app = FastAPI()
    app.include_router(auth.router)
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))
    with client:
        yield client, sent, path


def test_login_session_is_hashed_persistent_and_revocable(auth_setup):
    client, sent, path = auth_setup
    assert client.get("/api/auth/me").status_code == 401
    result = client.post("/api/auth/request-code", json={"email": "  User@Example.com  "})
    assert result.status_code == 204 and result.content == b""
    assert len(sent) == 1 and sent[0][0] == "user@example.com"
    code = sent[0][1]
    with sqlite3.connect(path) as db:
        digest = db.execute("SELECT code_digest FROM auth_codes").fetchone()[0]
        assert code not in digest and code != digest
    result = client.post("/api/auth/verify-code", json={"email": "user@example.com", "code": code})
    assert result.status_code == 200 and result.json() == {"email": "user@example.com"}
    cookie = result.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    token = client.cookies.get("inspiration_session")
    with sqlite3.connect(path) as db:
        token_digest = db.execute("SELECT token_digest FROM auth_sessions").fetchone()[0]
        assert token_digest == hashlib.sha256(token.encode("ascii")).hexdigest()
        assert token != token_digest
    assert client.get("/api/auth/me").json() == {"email": "user@example.com"}
    assert client.post("/api/auth/request-code", json={"email": "user@example.com"}).status_code == 429
    assert client.get("/api/auth/me", headers={"X-Expected-Account": "USER@EXAMPLE.COM"}).status_code == 200
    mismatch = client.get("/api/auth/me", headers={"X-Expected-Account": "other@example.com"})
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"] == "Account changed"
    assert client.post("/api/auth/verify-code", json={"email": "user@example.com", "code": code}).status_code == 400
    assert client.post("/api/auth/logout").status_code == 204
    client.cookies.set("inspiration_session", token)
    assert client.get("/api/auth/me").status_code == 401


def test_wrong_expired_and_exhausted_codes(auth_setup):
    client, sent, path = auth_setup
    assert client.post("/api/auth/request-code", json={"email": "a@example.com"}).status_code == 204
    code = sent[-1][1]
    wrong = "000000" if code != "000000" else "000001"
    for _ in range(5):
        assert client.post("/api/auth/verify-code", json={"email": "a@example.com", "code": wrong}).status_code == 400
    assert client.post("/api/auth/verify-code", json={"email": "a@example.com", "code": code}).status_code == 400
    assert client.post("/api/auth/request-code", json={"email": "b@example.com"}).status_code == 204
    with sqlite3.connect(path) as db:
        db.execute("UPDATE auth_codes SET expires_at=0 WHERE email='b@example.com'")
    assert client.post("/api/auth/verify-code", json={"email": "b@example.com", "code": sent[-1][1]}).status_code == 400


def test_cooldown_ip_rate_limit_and_bad_email(auth_setup):
    client, sent, _ = auth_setup
    assert client.post("/api/auth/request-code", json={"email": "a@example.com"}).status_code == 204
    assert client.post("/api/auth/request-code", json={"email": "a@example.com"}).status_code == 429
    for i in range(19):
        assert client.post("/api/auth/request-code", json={"email": f"x{i}@example.com"}).status_code == 204
    assert client.post("/api/auth/request-code", json={"email": "other@example.com"}).status_code == 429
    assert len(sent) == 20
    assert client.post("/api/auth/request-code", json={"email": "bad@@example.com"}).status_code == 422


def test_delivery_failure_never_reveals_or_leaves_a_valid_code(auth_setup, monkeypatch):
    client, sent, path = auth_setup
    monkeypatch.setattr(auth, "_send_code", lambda *_: (_ for _ in ()).throw(RuntimeError("secret provider error")))
    response = client.post("/api/auth/request-code", json={"email": "a@example.com"})
    assert response.status_code == 503
    assert "secret provider error" not in response.text
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM auth_codes").fetchone()[0] == 0
    assert client.post("/api/auth/request-code", json={"email": "a@example.com"}).status_code == 429
    assert sent == []


def test_local_guard_and_expired_session(auth_setup):
    client, sent, path = auth_setup
    assert client.post("/api/auth/request-code", headers={"Origin": "https://evil.example"}, json={"email": "a@example.com"}).status_code == 403
    assert client.post("/api/auth/request-code", headers={"Host": "malicious.example"}, json={"email": "a@example.com"}).status_code == 403
    assert client.post("/api/auth/request-code", json={"email": "a@example.com"}).status_code == 204
    assert client.post("/api/auth/verify-code", json={"email": "a@example.com", "code": sent[-1][1]}).status_code == 200
    with sqlite3.connect(path) as db:
        db.execute("UPDATE auth_sessions SET expires_at=0")
    assert client.get("/api/auth/me").status_code == 401
    assert client.post("/api/auth/logout").status_code == 204


def test_email_delivery_requires_explicit_configuration(auth_setup, monkeypatch):
    client, _, path = auth_setup
    monkeypatch.setattr(auth, "_send_code", REAL_SEND_CODE)
    monkeypatch.delenv("INSPIRATION_MAIL_BACKEND", raising=False)
    response = client.post("/api/auth/request-code", json={"email": "a@example.com"})
    assert response.status_code == 503
    assert response.json()["detail"] == "Email delivery unavailable"
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM auth_codes").fetchone()[0] == 0


def test_stale_account_header_cannot_logout_current_user(auth_setup):
    client, sent, _ = auth_setup
    for email in ("a@example.com", "b@example.com"):
        assert client.post("/api/auth/request-code", json={"email": email}).status_code == 204
        assert client.post("/api/auth/verify-code", json={"email": email, "code": sent[-1][1]}).status_code == 200
    result = client.post("/api/auth/logout", headers={"X-Expected-Account": "a@example.com"})
    assert result.status_code == 409
    assert result.json()["detail"] == "Account changed"
    assert "set-cookie" not in result.headers
    assert client.get("/api/auth/me").json() == {"email": "b@example.com"}
    assert client.post("/api/auth/logout", headers={"X-Expected-Account": "b@example.com"}).status_code == 204
    assert client.get("/api/auth/me").status_code == 401
