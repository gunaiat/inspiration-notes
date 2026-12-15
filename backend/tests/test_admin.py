"""Role enforcement, account lifecycle and settings consumers."""

from contextlib import closing

import pytest

from app.database import connect

ADMIN = {"X-Expected-Account": "alice@example.com"}
MEMBER = {"X-Expected-Account": "bob@example.com"}
OVERVIEW = "/api/admin/overview"
SETTINGS = "/api/admin/settings"


@pytest.fixture
def accounts(clients):
    with closing(connect()) as db, db:
        db.execute("UPDATE auth_users SET is_admin=1 WHERE email='alice@example.com'")
    return clients


def test_admin_visibility_and_identity(accounts):
    admin, member, guest = accounts
    assert guest.get(OVERVIEW, headers=ADMIN).status_code == 401
    assert member.get(OVERVIEW, headers=MEMBER).status_code == 403
    assert admin.get(OVERVIEW).status_code == 422
    assert admin.get(OVERVIEW, headers=MEMBER).status_code == 409
    assert admin.get(OVERVIEW, headers={**ADMIN, "Origin": "https://example.com"}).status_code == 403
    response = admin.get(OVERVIEW, headers=ADMIN)
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["events"] == []
    assert response.json()["note_count"] == 0
    assert "file_count" not in response.json()
    assert [user["is_admin"] for user in response.json()["users"]] == [True, False]
    assert "password" not in response.text and "scrypt" not in response.text


def test_disable_reenable_and_revoke_old_sessions(accounts):
    admin, member, _ = accounts
    first, second = admin.get(OVERVIEW, headers=ADMIN).json()["users"]
    path = "/api/admin/users/" + second["id"]
    enabled = {"is_active": True, "ai_call_limit": None}
    disabled = {"is_active": False, "ai_call_limit": 0, "expected": enabled}
    assert member.patch(path, json=disabled, headers=MEMBER).status_code == 403
    assert admin.patch("/api/admin/users/" + first["id"], json=disabled, headers=ADMIN).status_code == 409
    for invalid in ({"is_admin": True}, {"ai_call_limit": -1}, {"ai_call_limit": True}, {"is_active": 1}):
        assert admin.patch(path, json={**disabled, **invalid}, headers=ADMIN).status_code == 422
    assert admin.patch(path, json=disabled, headers=ADMIN).status_code == 204
    view = admin.get(OVERVIEW, headers=ADMIN).json()
    assert view["users"][1] == {**second, "is_active": False, "ai_call_limit": 0}
    event, = view["events"]
    assert event["actor"] == first["email"] and event["action"] == "user_updated"
    assert event["target"] == second["email"]
    assert member.get("/api/auth/me").status_code == 401
    credentials = {"email": second["email"], "password": "test-password"}
    assert member.post("/api/auth/login", json=credentials).status_code == 401
    stale = {**enabled, "ai_call_limit": 5, "expected": enabled}
    assert admin.patch(path, json=stale, headers=ADMIN).status_code == 409
    assert not admin.get(OVERVIEW, headers=ADMIN).json()["users"][1]["is_active"]
    restore = {**enabled, "expected": {"is_active": False, "ai_call_limit": 0}}
    assert admin.patch(path, json=restore, headers=ADMIN).status_code == 204
    assert member.get("/api/auth/me").status_code == 401
    assert member.post("/api/auth/login", json=credentials).status_code == 200
    assert admin.get(OVERVIEW, headers=ADMIN).json()["users"][1] == second


def test_registration_and_private_content(accounts, monkeypatch):
    admin, member, guest = accounts
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    payload = admin.get(SETTINGS, headers=ADMIN).json()
    del payload["ai_key_set"], payload["smtp_password_set"]
    payload.update(registration_enabled=False, mail_backend="console")
    assert admin.put(SETTINGS, headers=ADMIN, json=payload).status_code == 200
    assert guest.post("/api/auth/request-code", json={"email": "new@example.com"}).status_code == 403
    note = {"title": "personal", "content": "secret memo"}
    assert member.post("/api/notes", json=note, headers=MEMBER).status_code == 201
    view = admin.get(OVERVIEW, headers=ADMIN)
    assert view.json()["note_count"] == 1
    assert view.json()["events"][0]["action"] == "settings_saved"
    for private in ("personal", "secret memo"):
        assert private not in view.text


def test_legacy_files_are_untouched_and_no_longer_exposed(accounts):
    admin, member, _ = accounts
    with closing(connect()) as db, db:
        db.execute("CREATE TABLE files (id TEXT PRIMARY KEY, content BLOB)")
        db.execute("INSERT INTO files VALUES ('old', ?)", (b"private",))
    assert member.get("/api/files", headers=MEMBER).status_code == 404
    assert member.post("/api/files", headers=MEMBER, content=b"new").status_code == 404
    assert member.get("/api/files/old", headers=MEMBER).status_code == 404
    assert "file_count" not in admin.get(OVERVIEW, headers=ADMIN).json()
    with closing(connect()) as db:
        assert db.execute("SELECT content FROM files WHERE id='old'").fetchone()[0] == b"private"
