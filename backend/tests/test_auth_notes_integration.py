"""Exercise note isolation using real verified registrations and cookies."""

from contextlib import ExitStack
import sqlite3

from fastapi.testclient import TestClient
import pytest

from app import auth, settings
from app.main import app


@pytest.fixture
def accounts(monkeypatch, tmp_path):
    database = tmp_path / "integration.sqlite3"
    monkeypatch.setenv("INSPIRATION_NOTES_DB_PATH", str(database))
    monkeypatch.setenv("INSPIRATION_AUTH_SECRET", "integration-test-secret")
    sent = {}
    monkeypatch.setattr(auth, "_send_code", lambda email, code: sent.__setitem__(email, code))
    with ExitStack() as stack:
        alice = stack.enter_context(TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50001)))
        bob = stack.enter_context(TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50002)))
        yield alice, bob, sent, database


def login(client, sent, email):
    assert client.post("/api/auth/request-code", json={"email": email}).status_code == 204
    response = client.post("/api/auth/register", json={"email": email, "code": sent[email], "password": "test-password"})
    assert response.status_code == 200
    assert response.json() == {"email": email, "is_admin": False}


def test_real_sessions_isolate_notes_and_logout(accounts):
    alice, bob, sent, _ = accounts
    login(alice, sent, "alice@example.com")
    login(bob, sent, "bob@example.com")
    note = alice.post("/api/notes", json={"title": "Alice", "content": "私有内容"}).json()
    note_url = f"/api/notes/{note['id']}"

    assert bob.get("/api/notes").json() == []
    assert bob.get(note_url).status_code == 404
    assert bob.put(note_url, json={"title": "更改", "content": "内容", "expected_updated_at": note["updated_at"]}).status_code == 404
    assert bob.delete(note_url, params={"expected_updated_at": note["updated_at"]}).status_code == 404
    assert alice.get(note_url).json() == note

    # A stale tab must never write using another account's cookie.
    headers = {"X-Expected-Account": "alice@example.com"}
    assert bob.post("/api/notes", headers=headers, json={"title": "错误账号", "content": "内容"}).status_code == 409
    assert bob.post("/api/notes/import-legacy", headers=headers).status_code == 409
    assert bob.get("/api/notes").json() == []

    # A stale tab must not revoke a different account's active session either.
    assert bob.post("/api/auth/logout", headers=headers).status_code == 409
    assert bob.get("/api/auth/me").json() == {"email": "bob@example.com", "is_admin": False}
    assert alice.post("/api/auth/logout", headers=headers).status_code == 204
    assert alice.get("/api/notes").status_code == 401
    assert bob.get("/api/auth/me").json() == {"email": "bob@example.com", "is_admin": False}


def test_legacy_notes_require_explicit_import_into_one_real_account(accounts):
    alice, bob, sent, database = accounts
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE notes (id TEXT PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
        db.execute(
            "INSERT INTO notes VALUES (?, ?, ?, ?, ?)",
            ("old-id", "旧笔记", "# 保存原文", "2025-01-01T00:00:00Z", "2025-01-02T00:00:00Z"),
        )

    login(alice, sent, "alice@example.com")
    login(bob, sent, "bob@example.com")
    assert alice.get("/api/notes").json() == []
    assert bob.get("/api/notes").json() == []
    assert alice.get("/api/notes/legacy-count").json() == {"count": 1}
    assert alice.get("/api/notes/old-id").status_code == 404
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT owner_id, content FROM notes WHERE id='old-id'").fetchone() == (None, "# 保存原文")

    assert alice.post("/api/notes/import-legacy", headers={"X-Expected-Account": "alice@example.com"}).json() == {"imported": 1}
    assert alice.post("/api/notes/import-legacy").json() == {"imported": 0}
    assert alice.get("/api/notes/old-id").json() == {
        "id": "old-id", "title": "旧笔记", "content": "# 保存原文",
        "created_at": "2025-01-01T00:00:00Z", "updated_at": "2025-01-02T00:00:00Z",
    }
    assert bob.get("/api/notes").json() == []
    assert bob.get("/api/notes/old-id").status_code == 404
    assert bob.post("/api/notes/import-legacy").json() == {"imported": 0}


def test_first_password_preserves_legacy_identity_and_data_when_registration_is_closed(accounts, monkeypatch):
    alice, old_tab, sent, database = accounts
    email = "legacy@example.com"
    token = "A" * 43
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE auth_users (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, created_at INTEGER NOT NULL)")
        db.execute("INSERT INTO auth_users VALUES ('legacy-id', ?, 123)", (email,))
        db.execute("CREATE TABLE auth_sessions (token_digest TEXT PRIMARY KEY, user_id TEXT, expires_at INTEGER)")
        db.execute("INSERT INTO auth_sessions VALUES (?, 'legacy-id', 9999999999)", (auth._token_digest(token),))
        db.execute(
            "CREATE TABLE notes (id TEXT PRIMARY KEY, title TEXT, content TEXT, created_at TEXT, updated_at TEXT, owner_id TEXT)"
        )
        db.execute("INSERT INTO notes VALUES ('n', '旧笔记', '保留数据', '2025', '2025', 'legacy-id')")

    monkeypatch.setattr(settings, "registration_enabled", lambda: False)
    old_tab.cookies.set("inspiration_session", token)
    assert old_tab.get("/api/auth/me").json() == {"email": email, "is_admin": False}
    assert alice.post("/api/auth/login", json={"email": email, "password": "test-password"}).status_code == 401
    login(alice, sent, email)
    assert old_tab.get("/api/auth/me").status_code == 401
    assert alice.get("/api/notes/n").json()["content"] == "保留数据"
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT id,created_at,is_admin,is_active FROM auth_users").fetchall() == [("legacy-id", 123, 0, 1)]
