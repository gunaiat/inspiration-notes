"""Exercise real request handling, persistence and authentication boundaries."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import sqlite3

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

from app import auth, settings

REAL_SEND_CODE = auth._send_code
PASSWORD = "测试密码-123456"


def register(client, email, code, password=PASSWORD):
    return client.post("/api/auth/register", json={"email": email, "code": code, "password": password})


@pytest.fixture
def auth_setup(monkeypatch, tmp_path):
    path = tmp_path / "auth.sqlite3"
    monkeypatch.setenv("INSPIRATION_NOTES_DB_PATH", str(path))
    monkeypatch.setenv("INSPIRATION_AUTH_SECRET", "local-test-secret")
    sent = []
    monkeypatch.setattr(auth, "_send_code", lambda email, code: sent.append((email, code)))
    app = FastAPI()
    app.include_router(auth.router)

    @app.get("/admin")
    def admin_only(admin_id: str = Depends(auth.require_admin)):
        return {"id": admin_id}

    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))
    with client:
        yield client, sent, path


def test_https_automatically_marks_the_session_secure(auth_setup, monkeypatch):
    client, sent, _ = auth_setup
    monkeypatch.delenv("INSPIRATION_COOKIE_SECURE", raising=False)
    client.base_url = "https://localhost"
    email = "member@example.com"
    assert client.post("/api/auth/request-code", json={"email": email}).status_code == 204
    response = register(client, email, sent[-1][1])
    assert "secure" in response.headers["set-cookie"].lower()
    assert client.get("http://localhost/api/auth/me").status_code == 401
    assert client.get("/api/auth/me").status_code == 200


def test_login_session_is_hashed_persistent_and_revocable(auth_setup):
    client, sent, path = auth_setup
    assert client.get("/api/auth/me").status_code == 401
    result = client.post("/api/auth/request-code", json={"email": "  User@Example.com  "})
    assert result.status_code == 204 and result.content == b""
    assert len(sent) == 1 and sent[0][0] == "user@example.com"
    code = sent[0][1]
    with sqlite3.connect(path) as db:
        digest = db.execute("SELECT code_digest FROM auth_codes").fetchone()[0]
        assert digest == auth._code_digest("user@example.com", code) and code != digest
    result = register(client, "user@example.com", code)
    assert result.status_code == 200 and result.json() == {"email": "user@example.com", "is_admin": False}
    cookie = result.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    token = client.cookies.get("inspiration_session")
    with sqlite3.connect(path) as db:
        token_digest = db.execute("SELECT token_digest FROM auth_sessions").fetchone()[0]
        assert token_digest == hashlib.sha256(token.encode("ascii")).hexdigest()
        assert token != token_digest
    assert client.get("/api/auth/me").json() == {"email": "user@example.com", "is_admin": False}
    assert client.post("/api/auth/request-code", json={"email": "user@example.com"}).status_code == 409
    assert client.get("/api/auth/me", headers={"X-Expected-Account": "USER@EXAMPLE.COM"}).status_code == 200
    mismatch = client.get("/api/auth/me", headers={"X-Expected-Account": "other@example.com"})
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"] == "Account changed"
    assert register(client, "user@example.com", code, "other-password").status_code == 409
    assert client.post("/api/auth/logout").status_code == 204
    client.cookies.set("inspiration_session", token)
    assert client.get("/api/auth/me").status_code == 401
    login = client.post("/api/auth/login", json={"email": "USER@example.com", "password": PASSWORD})
    assert login.status_code == 200 and login.json() == result.json()
    assert client.post("/api/auth/verify-code", json={"email": "user@example.com", "code": code}).status_code == 404


def test_wrong_expired_and_exhausted_codes(auth_setup):
    client, sent, path = auth_setup
    assert client.post("/api/auth/request-code", json={"email": "a@example.com"}).status_code == 204
    code = sent[-1][1]
    wrong = "000000" if code != "000000" else "000001"
    for _ in range(5):
        assert register(client, "a@example.com", wrong).status_code == 400
    assert register(client, "a@example.com", code).status_code == 400
    assert client.post("/api/auth/request-code", json={"email": "b@example.com"}).status_code == 204
    with sqlite3.connect(path) as db:
        db.execute("UPDATE auth_codes SET expires_at=0 WHERE email='b@example.com'")
    assert register(client, "b@example.com", sent[-1][1]).status_code == 400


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
    assert register(client, "a@example.com", sent[-1][1]).status_code == 200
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
        assert register(client, email, sent[-1][1]).status_code == 200
    result = client.post("/api/auth/logout", headers={"X-Expected-Account": "a@example.com"})
    assert result.status_code == 409
    assert result.json()["detail"] == "Account changed"
    assert "set-cookie" not in result.headers
    assert client.get("/api/auth/me").json() == {"email": "b@example.com", "is_admin": False}
    assert client.post("/api/auth/logout", headers={"X-Expected-Account": "b@example.com"}).status_code == 204
    assert client.get("/api/auth/me").status_code == 401


def test_console_delivery_header_only_for_console(auth_setup, monkeypatch):
    client, _, _ = auth_setup
    monkeypatch.setattr(auth, "_send_code", REAL_SEND_CODE)
    monkeypatch.setattr(settings, "send_code", lambda email, code: "console")
    local = client.post("/api/auth/request-code", json={"email": "local@example.com"})
    assert local.status_code == 204 and local.headers["X-Code-Delivery"] == "console"
    monkeypatch.setattr(settings, "send_code", lambda email, code: "smtp")
    remote = client.post("/api/auth/request-code", json={"email": "remote@example.com"})
    assert remote.status_code == 204 and "X-Code-Delivery" not in remote.headers


def test_password_validation_and_privacy(auth_setup):
    client, sent, path = auth_setup
    email = "test@example.com"
    assert client.post("/api/auth/request-code", json={"email": email}).status_code == 204
    code = sent[-1][1]
    for password in ("1234567", " " * 8, "a" * 129, 12345678, None):
        assert register(client, email, code, password).status_code == 422
    for route, extra in (("register", {"code": code}), ("login", {}), ("setup-admin", {"token": "local-secret"})):
        payload = {"email": email, "password": PASSWORD, "is_admin": True, **extra}
        response = client.post("/api/auth/" + route, json=payload)
        assert response.status_code == 422
        assert all(value not in response.text for value in (PASSWORD, code, "local-secret", email))
    assert register(client, email, code, " 保留空格 123 ").status_code == 200
    second = "second@example.com"
    assert client.post("/api/auth/request-code", json={"email": second}).status_code == 204
    assert register(client, second, sent[-1][1], " 保留空格 123 ").status_code == 200
    with sqlite3.connect(path) as db:
        hashes = [row[0] for row in db.execute("SELECT password_hash FROM auth_users")]
        assert hashes[0] != hashes[1] and all(value.startswith("scrypt$") for value in hashes)
        assert "保留空格" not in "\n".join(db.iterdump())
        assert db.execute("SELECT count(*) FROM auth_codes").fetchone()[0] == 0
    assert client.post("/api/auth/login", json={"email": email, "password": "保留空格 123"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": email, "password": " 保留空格 123 "}).status_code == 200


def test_password_attempt_limit_and_disabled_sessions(auth_setup):
    client, sent, path = auth_setup
    email = "a@example.com"
    credentials = {"email": email, "password": PASSWORD}
    unknown = client.post("/api/auth/login", json=credentials)
    assert unknown.status_code == 401
    assert client.post("/api/auth/request-code", json={"email": email}).status_code == 204
    assert register(client, email, sent[-1][1]).status_code == 200
    assert client.post("/api/auth/login", json=credentials).status_code == 200
    for _ in range(5):
        invalid = client.post("/api/auth/login", json={**credentials, "password": "wrong-password"})
        assert invalid.status_code == 401 and invalid.json() == unknown.json()
    assert client.post("/api/auth/login", json=credentials).status_code == 429
    with sqlite3.connect(path) as db:
        db.execute("UPDATE auth_events SET created_at=0")
    assert client.post("/api/auth/login", json=credentials).status_code == 200
    with sqlite3.connect(path) as db:
        db.execute("UPDATE auth_users SET is_active=0")
    assert client.get("/api/auth/me").status_code == 401
    assert client.post("/api/auth/login", json=credentials).status_code == 401
    assert client.post("/api/auth/request-code", json={"email": email}).status_code == 403
    assert register(client, email, sent[-1][1]).status_code == 403


def test_register_checks_policy_again_after_code_was_sent(auth_setup, monkeypatch):
    client, sent, _ = auth_setup
    email = "a@example.com"
    assert client.post("/api/auth/request-code", json={"email": email}).status_code == 204
    monkeypatch.setattr(settings, "registration_enabled", lambda: False)
    assert register(client, email, sent[-1][1]).status_code == 403
    assert client.post("/api/auth/request-code", json={"email": "other@example.com"}).status_code == 403
    assert len(sent) == 1


def test_admin_setup_requires_local_credential_and_never_promotes_an_existing_user(auth_setup):
    client, sent, path = auth_setup
    token_file = Path(str(path) + ".setup-token")
    email = "user@example.com"
    assert client.post("/api/auth/request-code", json={"email": email}).status_code == 204
    assert register(client, email, sent[-1][1]).json() == {"email": email, "is_admin": False}
    assert client.get("/admin", headers={"X-Expected-Account": email}).status_code == 403
    assert client.get("/api/auth/setup-status", headers={"Origin": "https://evil.example"}).status_code == 403
    assert not token_file.exists()
    assert client.get("/api/auth/setup-status").json() == {"required": True}
    token = token_file.read_text(encoding="ascii")
    assert client.get("/api/auth/setup-status").json() == {"required": True}
    assert token_file.read_text(encoding="ascii") == token
    setup = {"email": "admin@example.com", "password": PASSWORD, "token": token}
    invalid = client.post("/api/auth/setup-admin", json={**setup, "token": "invalid-token"})
    assert invalid.status_code == 403 and token not in invalid.text
    assert client.post("/api/auth/setup-admin", json={**setup, "email": email}).status_code == 409
    assert client.get("/api/auth/me").json() == {"email": email, "is_admin": False}
    response = client.post("/api/auth/setup-admin", json=setup)
    assert response.status_code == 200 and response.json() == {"email": setup["email"], "is_admin": True}
    assert client.get("/api/auth/me").json() == response.json()
    assert client.post("/api/auth/setup-admin", json={**setup, "email": "other@example.com"}).status_code == 409
    assert client.get("/api/auth/setup-status").json() == {"required": False}
    assert not token_file.exists()
    assert client.get("/admin").status_code == 422
    assert client.get("/admin", headers={"X-Expected-Account": email}).status_code == 409
    with sqlite3.connect(path) as db:
        assert token not in "\n".join(db.iterdump())
        admin = db.execute("SELECT id FROM auth_users WHERE is_admin=1").fetchone()[0]
    assert client.get("/admin", headers={"X-Expected-Account": setup["email"]}).json() == {"id": admin}
    assert len(sent) == 1


def test_only_one_bootstrap_can_win(auth_setup, monkeypatch):
    client, sent, path = auth_setup
    monkeypatch.setattr(settings, "registration_enabled", lambda: False)
    assert client.get("/api/auth/setup-status").json() == {"required": True}
    token = Path(str(path) + ".setup-token").read_text(encoding="ascii")

    def initialize(index):
        with TestClient(client.app, base_url="http://localhost", client=("127.0.0.1", 50001)) as other:
            payload = {"email": f"admin{index}@example.com", "password": PASSWORD, "token": token}
            return other.post("/api/auth/setup-admin", json=payload).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(initialize, range(2))) == [200, 409]
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM auth_users WHERE is_admin=1").fetchone()[0] == 1
    assert sent == []


def test_reissued_setup_credential_invalidates_the_lost_one(auth_setup):
    client, _, path = auth_setup
    credentials = {"email": "admin@example.com", "password": "界" * 128}
    assert client.post("/api/auth/setup-admin", json={**credentials, "token": ""}).status_code == 403
    assert client.get("/api/auth/setup-status").json() == {"required": True}
    token_file = Path(str(path) + ".setup-token")
    old = token_file.read_text(encoding="ascii")
    token_file.unlink()
    assert client.get("/api/auth/setup-status").json() == {"required": True}
    token = token_file.read_text(encoding="ascii")
    assert token != old
    assert client.post("/api/auth/setup-admin", json={**credentials, "token": old}).status_code == 403
    assert client.post("/api/auth/setup-admin", json={**credentials, "token": token}).status_code == 200
    assert client.post("/api/auth/logout").status_code == 204
    assert client.post("/api/auth/login", json=credentials).json() == {"email": credentials["email"], "is_admin": True}


def test_simultaneous_registration_can_consume_a_code_only_once(auth_setup):
    client, sent, path = auth_setup
    email = "user@example.com"
    assert client.post("/api/auth/request-code", json={"email": email}).status_code == 204
    code = sent[-1][1]

    def submit(password):
        with TestClient(client.app, base_url="http://localhost", client=("127.0.0.1", 50001)) as other:
            return register(other, email, code, password).status_code, password

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, ["first-password", "second-password"]))
    assert sorted(status for status, _ in results) == [200, 409]
    winner = next(password for status, password in results if status == 200)
    assert client.post("/api/auth/login", json={"email": email, "password": winner}).status_code == 200
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM auth_users").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM auth_codes").fetchone()[0] == 0
