"""Boot the real application against synthetic, pre-upgrade SQLite files.

Freeze the historical schemas here so a change to today's table builders cannot
silently update the fixtures. Each TestClient context starts a new app lifespan.
"""

from contextlib import closing
import sqlite3

from fastapi.testclient import TestClient
import pytest

from app import auth
from app.main import app


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "upgrade.sqlite3"
    monkeypatch.setenv("INSPIRATION_NOTES_DB_PATH", str(path))
    yield path
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def start():
    return TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50001))


def search(client, word):
    response = client.post("/api/knowledge/search", json={"question": word})
    assert response.status_code == 200, response.text
    return [(hit["note_id"], hit["kind"], hit["seconds"]) for hit in response.json()["results"]]


def test_single_user_import_then_edit_and_restore_across_restarts(database, monkeypatch):
    # PR #2 (a1dae5f): notes._connect, before accounts and model metadata.
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript("""
            CREATE TABLE notes (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            INSERT INTO notes VALUES
                ('n', '旧版笔记', '原始记录 alpha', '2025-01-01T00:00:00Z', '2025-01-02T00:00:00Z');
        """)
    sent = {}
    monkeypatch.setattr(auth, "_send_code", lambda email, code: sent.__setitem__(email, code))
    login = {"email": "alice@example.com", "password": "test-password"}
    headers = {"X-Expected-Account": login["email"]}
    with start() as client:
        assert client.post("/api/auth/request-code", json={"email": login["email"]}).status_code == 204
        assert client.post("/api/auth/register", json={**login, "code": sent[login["email"]]}).is_success
        client.headers.update(headers)
        assert search(client, "alpha") == []
        assert client.get("/api/notes/legacy-count").json() == {"count": 1}

    with start() as client:
        assert client.post("/api/auth/login", json=login).is_success
        client.headers.update(headers)
        assert client.post("/api/notes/import-legacy").json() == {"imported": 1}
        assert search(client, "alpha") == [("n", "note", None)]
        original = client.get("/api/notes/n").json()
        assert original["updated_at"] == "2025-01-02T00:00:00Z"
        edit = client.put("/api/notes/n", json={
            "title": "修订版", "content": "修订记录 beta", "expected_updated_at": original["updated_at"],
        })
        assert edit.status_code == 200, edit.text

    with start() as client:
        assert client.post("/api/auth/login", json=login).is_success
        client.headers.update(headers)
        assert client.post("/api/notes/import-legacy").json() == {"imported": 0}
        assert search(client, "alpha") == []
        assert search(client, "beta") == [("n", "note", None)]
        revision, = client.get("/api/notes/n/versions").json()["history"]
        assert revision["updated_at"] == original["updated_at"]
        restored = client.post(f"/api/notes/n/versions/{revision['id']}/restore", json={
            "expected_updated_at": edit.json()["updated_at"],
        })
        assert restored.status_code == 200
        assert restored.json()["content"] == "原始记录 alpha"
        assert restored.json()["title"] == "旧版笔记"
        assert restored.json()["created_at"] == "2025-01-01T00:00:00Z"
        assert search(client, "beta") == []
        assert search(client, "alpha") == [("n", "note", None)]


def test_sessions_tasks_and_caption_edits_survive_upgrade_and_restart(database):
    # PR #14 (4455cc5): auth, notes, tasks and note_sources, before caption versions.
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript("""
            CREATE TABLE auth_users (
                id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, created_at INTEGER NOT NULL,
                password_hash TEXT, is_admin INTEGER NOT NULL DEFAULT 0, is_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE auth_sessions (
                token_digest TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE notes (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, owner_id TEXT
            );
            CREATE TABLE note_sources (
                note_id TEXT PRIMARY KEY REFERENCES notes(id) ON DELETE CASCADE, owner_id TEXT NOT NULL,
                url TEXT NOT NULL, title TEXT NOT NULL, duration INTEGER NOT NULL, transcript TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('captions', 'asr')), template_id TEXT NOT NULL
            );
            CREATE TABLE tasks (
                id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                url TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
                message TEXT, note_id TEXT, note_type TEXT, template_id TEXT, title TEXT
            );
            CREATE INDEX tasks_owner_created ON tasks(owner_id, created_at DESC, id DESC);
            INSERT INTO auth_users (id, email, created_at) VALUES
                ('a', 'alice@example.com', 123), ('b', 'bob@example.com', 456);
            INSERT INTO notes VALUES
                ('n', '课程', '笔记正文', '2025-01-01T00:00:00Z', '2025-01-02T00:00:00Z', 'a');
            INSERT INTO note_sources VALUES
                ('n', 'a', 'https://www.bilibili.com/video/BV1xx411c7mD/', '课程', 60,
                 '[00:00:07] 合并 merge', 'captions', 'course');
            INSERT INTO tasks SELECT 'done', 'a', url, 'completed', '2025-01-01T00:00:00Z',
                NULL, 'n', '课程笔记', template_id, title FROM note_sources;
            INSERT INTO tasks SELECT 'pending', 'b', url, 'generating', '2025-01-02T00:00:00Z',
                NULL, NULL, '课程笔记', template_id, title FROM note_sources;
        """)
        for owner in ("a", "b"):
            db.execute("INSERT INTO auth_sessions VALUES (?, ?, 9999999999)", (auth._token_digest(owner * 43), owner))

    for version, term in enumerate(("merge", "rebase")):
        with start() as client:
            client.cookies.set("inspiration_session", "b" * 43)
            client.headers["X-Expected-Account"] = "bob@example.com"
            task, = client.get("/api/tasks").json()
            assert (task["id"], task["status"]) == ("pending", "failed")
            assert client.post("/api/notes/import-legacy").json() == {"imported": 0}
            assert client.get("/api/notes/n/source").status_code == 404
            assert search(client, term) == []

            client.cookies.set("inspiration_session", "a" * 43)
            client.headers["X-Expected-Account"] = "alice@example.com"
            task, = client.get("/api/tasks").json()
            assert (task["id"], task["status"], task["note_id"]) == ("done", "completed", "n")
            assert search(client, term) == [("n", "transcript", 7)]
            source = client.get("/api/notes/n/source").json()
            assert source["version"] == version
            assert source["url"] == task["url"]
            if version == 0:
                assert source["transcript"] == "[00:00:07] 合并 merge"
                change = {"expected_version": 0, "index": 0, "text": "变基 rebase"}
                assert client.patch("/api/notes/n/source", json=change).is_success
            else:
                assert source["transcript"] == "[00:00:07] 变基 rebase"
                assert search(client, "merge") == []
