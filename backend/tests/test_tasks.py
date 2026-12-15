"""Task API uses real authentication sessions and persists per-account data."""

from contextlib import closing
from datetime import datetime

import pytest

from app.database import connect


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


def test_migrate_recent_models_only_from_the_owners_saved_notes(clients):
    alice, bob, _ = clients
    url = "https://www.bilibili.com/video/BV1xx411c7mD/"
    original = {"title": "旧笔记", "content": "正文", "model": "school/model:v2"}
    note = alice.post("/api/notes", json=original).json()
    for user in alice, bob:
        assert user.post("/api/tasks", json={"url": url}).is_success
    with closing(connect()) as db, db:
        # Simulate the schema that recorded the model only on the note. A
        # mismatched link must not disclose another account's model name.
        db.execute("ALTER TABLE tasks DROP COLUMN model")
        db.execute("UPDATE tasks SET status='completed', note_id=?", (note["id"],))
    [done] = alice.get("/api/tasks").json()
    assert done["model"] == original["model"]
    assert alice.get("/api/tasks/" + done["id"]).json()["model"] == original["model"]
    [unrelated] = bob.get("/api/tasks").json()
    assert "model" not in unrelated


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
