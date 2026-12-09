from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient
import pytest

from app.main import app
import app.notes as notes_module


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch, tmp_path):
    path = tmp_path / "notes.sqlite3"
    monkeypatch.setenv("INSPIRATION_NOTES_DB_PATH", str(path))
    return path


@pytest.fixture
def client(database):
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000)) as test_client:
        yield test_client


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
