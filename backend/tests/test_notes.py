from concurrent.futures import ThreadPoolExecutor
import sqlite3
from threading import Barrier

from fastapi import Request
from fastapi.testclient import TestClient
import pytest

from app.main import app
from app.auth import require_user
import app.notes as notes_module


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch, tmp_path):
    path = tmp_path / "notes.sqlite3"
    monkeypatch.setenv("INSPIRATION_NOTES_DB_PATH", str(path))
    return path


@pytest.fixture
def client(database):
    app.dependency_overrides[require_user] = lambda: "user-one"
    try:
        with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000)) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(require_user, None)


def test_note_lifecycle_and_persistence(client, database):
    markdown = "# 标题\n\n- 项目一\n- **项目二**\n"
    response = client.post("/api/notes", json={"title": "  测试笔记  ", "content": markdown})
    assert response.status_code == 201
    note = response.json()
    assert note["title"] == "测试笔记"
    assert note["content"] == markdown
    assert note["created_at"] == note["updated_at"]
    note_id = note["id"]

    second = client.post("/api/notes", json={"title": "第二篇", "content": ""}).json()
    assert client.get(f"/api/notes/{note_id}").json() == note
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50001)) as restarted_client:
        assert restarted_client.get(f"/api/notes/{note_id}").json() == note

    updated = client.put(
        f"/api/notes/{note_id}",
        json={"title": "修改后", "content": "新内容", "expected_updated_at": note["updated_at"]},
    )
    assert updated.status_code == 200
    assert updated.json()["created_at"] == note["created_at"]
    assert updated.json()["content"] == "新内容"
    assert [item["id"] for item in client.get("/api/notes").json()] == [note_id, second["id"]]
    assert client.delete(f"/api/notes/{note_id}", params={"expected_updated_at": updated.json()["updated_at"]}).status_code == 204
    assert client.get(f"/api/notes/{note_id}").status_code == 404
    assert client.delete(f"/api/notes/{note_id}", params={"expected_updated_at": updated.json()["updated_at"]}).status_code == 404


def test_input_validation_and_unknown_note(client):
    for payload in (
        {"title": "   ", "content": ""},
        {"title": "x" * 201, "content": ""},
        {"title": "有效", "content": "x" * 1_000_001},
        {"title": "有效"},
        {"title": 42, "content": ""},
    ):
        assert client.post("/api/notes", json=payload).status_code == 422
    assert client.put("/api/notes/missing", json={"title": "有效", "content": "", "expected_updated_at": "old"}).status_code == 404
    assert client.put("/api/notes/missing", json={"title": "有效", "content": ""}).status_code == 422
    assert client.delete("/api/notes/missing").status_code == 422
    assert client.get("/api/notes").json() == []


def test_stale_edit_and_delete_never_overwrite_newer_content(client, monkeypatch):
    note = client.post("/api/notes", json={"title": "笔记", "content": "初始"}).json()
    note_id = note["id"]
    original_version = note["updated_at"]
    monkeypatch.setattr(notes_module, "_now", lambda: original_version)
    payload = {"title": "笔记", "content": "第一个编辑", "expected_updated_at": original_version}
    first = client.put(f"/api/notes/{note_id}", json=payload)
    assert first.status_code == 200
    assert first.json()["updated_at"] > original_version
    stale = client.put(f"/api/notes/{note_id}", json={**payload, "content": "第二个编辑"})
    assert stale.status_code == 409
    assert client.delete(f"/api/notes/{note_id}", params={"expected_updated_at": original_version}).status_code == 409
    assert client.get(f"/api/notes/{note_id}").json() == first.json()


def test_simultaneous_edits_only_one_wins(client, database):
    note = client.post("/api/notes", json={"title": "笔记", "content": "初始"}).json()
    barrier = Barrier(2)

    def edit(content):
        with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50001)) as other:
            barrier.wait(timeout=5)
            response = other.put(
                f"/api/notes/{note['id']}",
                json={"title": "笔记", "content": content, "expected_updated_at": note["updated_at"]},
            )
            return response.status_code, content

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, ["标签页一", "标签页二"]))
    assert sorted(code for code, _ in results) == [200, 409]
    winner = next(content for code, content in results if code == 200)
    assert client.get(f"/api/notes/{note['id']}").json()["content"] == winner


def test_local_access_guard(client, database):
    assert client.get("/api/notes", headers={"Origin": "http://127.0.0.1:5173"}).status_code == 200
    assert client.get("/api/notes", headers={"Host": "localhost.attacker.example"}).status_code == 403
    assert client.get("/api/notes", headers={"Origin": "https://attacker.example"}).status_code == 403
    assert client.post(
        "/api/notes", headers={"Origin": "null"}, json={"title": "无效", "content": ""}
    ).status_code == 403
    with TestClient(app, base_url="http://localhost", client=("192.0.2.1", 50000)) as remote:
        assert remote.get("/api/notes").status_code == 403


def test_notes_require_a_session(database):
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000)) as guest:
        assert guest.get("/api/notes").status_code == 401
        assert guest.get("/api/notes/legacy-count").status_code == 401
        assert guest.post("/api/notes/import-legacy").status_code == 401


def test_accounts_cannot_read_modify_or_delete_each_others_notes(client):
    note = client.post("/api/notes", json={"title": "私有", "content": "原文"}).json()
    note_id = note["id"]
    app.dependency_overrides[require_user] = lambda: "user-two"
    assert client.get("/api/notes").json() == []
    assert client.get(f"/api/notes/{note_id}").status_code == 404
    assert client.put(
        f"/api/notes/{note_id}",
        json={"title": "篡改", "content": "内容", "expected_updated_at": note["updated_at"]},
    ).status_code == 404
    assert client.delete(
        f"/api/notes/{note_id}", params={"expected_updated_at": note["updated_at"]}
    ).status_code == 404
    app.dependency_overrides[require_user] = lambda: "user-one"
    assert client.get(f"/api/notes/{note_id}").json() == note


def test_legacy_notes_are_preserved_until_explicit_import(client, database):
    # Build the exact schema used before accounts existed.
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE notes (id TEXT PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
        db.execute("INSERT INTO notes VALUES (?, ?, ?, ?, ?)", ("old-note", "旧标题", "# 原来的内容", "2025-01-01T00:00:00Z", "2025-01-02T00:00:00Z"))

    assert client.get("/api/notes").json() == []
    assert client.get("/api/notes/old-note").status_code == 404
    assert client.get("/api/notes/legacy-count").json() == {"count": 1}
    # GET does not import anything; unclaimed data stays in the database.
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT owner_id, content FROM notes WHERE id = 'old-note'").fetchone() == (None, "# 原来的内容")
    assert client.post("/api/notes/import-legacy").json() == {"imported": 1}
    assert client.post("/api/notes/import-legacy").json() == {"imported": 0}
    assert client.get("/api/notes/legacy-count").json() == {"count": 0}
    note = client.get("/api/notes/old-note").json()
    assert note == {"id": "old-note", "title": "旧标题", "content": "# 原来的内容", "created_at": "2025-01-01T00:00:00Z", "updated_at": "2025-01-02T00:00:00Z"}
    app.dependency_overrides[require_user] = lambda: "user-two"
    assert client.get("/api/notes").json() == []
    assert client.get("/api/notes/old-note").status_code == 404
    assert client.post("/api/notes/import-legacy").json() == {"imported": 0}


def test_simultaneous_legacy_import_claims_each_note_once(client, database):
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE notes (id TEXT PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
        db.executemany(
            "INSERT INTO notes VALUES (?, ?, ?, ?, ?)",
            [(str(i), "旧笔记", "内容", "2025-01-01T00:00:00Z", "2025-01-01T00:00:00Z") for i in range(3)],
        )

    def user_from_header(request: Request) -> str:
        return request.headers["x-test-user"]

    app.dependency_overrides[require_user] = user_from_header
    barrier = Barrier(2)

    def claim(user_id):
        with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50001)) as other:
            barrier.wait(timeout=5)
            response = other.post("/api/notes/import-legacy", headers={"x-test-user": user_id})
            return user_id, response.status_code, response.json()["imported"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ["one", "two"]))
    assert sorted((code, count) for _, code, count in results) == [(200, 0), (200, 3)]
    winner = next(user for user, _, count in results if count == 3)
    loser = next(user for user, _, count in results if count == 0)
    assert len(client.get("/api/notes", headers={"x-test-user": winner}).json()) == 3
    assert client.get("/api/notes", headers={"x-test-user": loser}).json() == []
