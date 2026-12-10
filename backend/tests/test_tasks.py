"""Task API uses real authentication sessions and persists per-account data."""

from contextlib import ExitStack
from datetime import datetime

from fastapi.testclient import TestClient
import pytest

from app import auth
from app.main import app


@pytest.fixture
def clients(monkeypatch, tmp_path):
    monkeypatch.setenv("INSPIRATION_NOTES_DB_PATH", str(tmp_path / "tasks.sqlite3"))
    monkeypatch.setenv("INSPIRATION_AUTH_SECRET", "task-test-secret")
    sent = {}
    monkeypatch.setattr(auth, "_send_code", lambda email, code: sent.__setitem__(email, code))
    with ExitStack() as stack:
        alice = stack.enter_context(TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50001)))
        bob = stack.enter_context(TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50002)))
        guest = stack.enter_context(TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50003)))
        for client, email in [(alice, "alice@example.com"), (bob, "bob@example.com")]:
            assert client.post("/api/auth/request-code", json={"email": email}).status_code == 204
            assert client.post("/api/auth/verify-code", json={"email": email, "code": sent[email]}).status_code == 200
        yield alice, bob, guest


def test_task_lifecycle_persistence_and_isolation(clients):
    alice, bob, guest = clients
    url = "https://www.bilibili.com/video/BV1xx411c7mD/?p=2"
    assert guest.get("/api/tasks").status_code == 401
    assert guest.post("/api/tasks", json={"url": url}).status_code == 401
    assert guest.delete("/api/tasks/missing").status_code == 401

    created = alice.post("/api/tasks", json={"url": f"  {url}  "})
    assert created.status_code == 201
    task = created.json()
    assert set(task) == {"id", "url", "status", "created_at"}
    assert task["url"] == url
    assert task["status"] == "awaiting_integration"
    assert datetime.fromisoformat(task["created_at"].replace("Z", "+00:00")).utcoffset().total_seconds() == 0
    assert alice.get("/api/tasks").json() == [task]
    assert bob.get("/api/tasks").json() == []
    assert bob.delete(f"/api/tasks/{task['id']}").status_code == 404
    assert alice.get("/api/tasks").json() == [task]

    # A stale tab using another account's cookie cannot create or delete.
    stale = {"X-Expected-Account": "bob@example.com"}
    assert alice.post("/api/tasks", headers=stale, json={"url": url}).status_code == 409
    assert alice.delete(f"/api/tasks/{task['id']}", headers=stale).status_code == 409
    assert alice.get("/api/tasks").json() == [task]
    assert bob.get("/api/tasks").json() == []

    assert alice.delete(f"/api/tasks/{task['id']}", headers={"X-Expected-Account": "alice@example.com"}).status_code == 204
    assert alice.delete(f"/api/tasks/{task['id']}").status_code == 404
    assert alice.get("/api/tasks").json() == []


@pytest.mark.parametrize("url", [
    "https://www.bilibili.com/video/BV1xx411c7mD",
    "https://bilibili.com/video/BV1xx411c7mD?p=2#reply",
    "http://m.bilibili.com/video/av170001/",
])
def test_supported_video_urls(clients, url):
    alice, _, _ = clients
    response = alice.post("/api/tasks", json={"url": url})
    assert response.status_code == 201
    assert response.json()["url"] == url


@pytest.mark.parametrize("url", [
    "https://bilibili.com.attacker.example/video/BV1xx411c7mD",
    "https://www.bilibili.com@attacker.example/video/BV1xx411c7mD",
    "https://attacker.example@www.bilibili.com/video/BV1xx411c7mD",
    "https://www.bilibili.com:443/video/BV1xx411c7mD",
    "https://www.bilibili.com:bad/video/BV1xx411c7mD",
    "https://bilibili.com\\@attacker.example/video/BV1xx411c7mD",
    "https://www.bilibili.com/video/BV1xx411c7mD\n?p=1",
    "https://www.bilibili.com/video/BV1xx411c7mD/other",
    "https://www.bilibili.com/video/BVshort",
    "https://www.bilibili.com/video/av0",
    "https://www.bilibili.com/",
    "https://b23.tv/abcdefg",
    "file://www.bilibili.com/video/BV1xx411c7mD",
    "www.bilibili.com/video/BV1xx411c7mD",
    "x" * 2049,
    42,
])
def test_invalid_urls_do_not_create_tasks(clients, url):
    alice, _, _ = clients
    assert alice.post("/api/tasks", json={"url": url}).status_code == 422
    assert alice.get("/api/tasks").json() == []


def test_local_origin_restrictions(clients):
    alice, _, _ = clients
    url = "https://www.bilibili.com/video/BV1xx411c7mD"
    assert alice.get("/api/tasks", headers={"Origin": "https://attacker.example"}).status_code == 403
    assert alice.post("/api/tasks", headers={"Origin": "null"}, json={"url": url}).status_code == 403
    assert alice.delete("/api/tasks/missing", headers={"Host": "localhost.attacker.example"}).status_code == 403
