"""Course membership, lesson matching and progress in real isolated SQLite accounts."""

from contextlib import closing
from unittest.mock import AsyncMock

import pytest

from app import bilibili, courses, note_sources
from app.database import connect

API = "/api/courses"
ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}
BV = "BV1xx411c7mD"
URL = "https://www.bilibili.com/video/" + BV + "/"
P1 = bilibili.Part(1, "引言", 300, URL)
P2 = bilibili.Part(2, "概念", 300, URL + "?p=2")
OTHER = bilibili.Part(3, "实践", 200, "https://www.bilibili.com/video/BV1xx411c7mE/")


def note(client, title, headers=ALICE, content="笔记正文"):
    result = client.post("/api/notes", json=dict(title=title, content=content), headers=headers)
    assert result.status_code == 201, result.text
    return result.json()


def remove_note(client, item):
    assert client.delete("/api/notes/" + item["id"], headers=ALICE,
                         params={"expected_updated_at": item["updated_at"]}).status_code == 204


def create(client, **data):
    result = client.post(API, headers=ALICE, json=data)
    assert result.status_code == 201, result.text
    assert result.headers["cache-control"] == "no-store"
    course = result.json()
    assert "owner_id" not in course
    return API + "/" + course["id"], course


def test_access_and_atomic_membership(clients):
    alice, bob, guest = clients
    first = note(alice, "课程 A")
    other = note(bob, "课程 B", BOB)
    assert guest.get(API, headers=ALICE).status_code == 401
    assert alice.get(API).status_code == 422
    assert alice.get(API, headers=BOB).status_code == 409
    assert alice.get(API, headers={**ALICE, "Origin": "https://other.example.com"}).status_code == 403
    for data in ({}, {"title": " \n"}, {"url": "https://example.com/private"}, {"title": "a" * 201},
                 {"title": "A", "note_ids": [first["id"]] * 501}):
        rejected = alice.post(API, headers=ALICE, json=data)
        assert rejected.status_code == 422 and "private" not in rejected.text
    assert alice.post(API, headers=ALICE, json={"title": "课程", "note_ids": [
        first["id"], other["id"],
    ]}).status_code == 404
    assert alice.get(API, headers=ALICE).json() == []
    path, course = create(alice, title="我的课程", note_ids=[first["id"], first["id"]])
    assert alice.get(API, headers=ALICE).json() == [course]
    assert len(course["lessons"]) == 1 and not course["lessons"][0]["completed"]
    assert bob.get(API, headers=BOB).json() == []
    version = {"expected_updated_at": course["updated_at"]}
    assert bob.get(path, headers=BOB).status_code == 404
    assert bob.patch(path, headers=BOB, json=version).status_code == 404
    assert bob.post(path + "/sync", headers=BOB).status_code == 404
    assert bob.delete(path, headers=BOB, params=version).status_code == 404
    assert alice.patch(path, headers=ALICE, json={**version, "title": "changed", "order": [],
                                                "note_ids": [other["id"]]}).status_code == 404
    assert alice.get(path, headers=ALICE).json() == course


def test_edit_order_and_reading_progress(clients):
    alice, bob, _ = clients
    one, two, three = [note(alice, t) for t in "甲乙丙"]
    path, course = create(alice, title="空课程")
    assert alice.post(path + "/sync", headers=ALICE).status_code == 422
    before = {"expected_updated_at": course["updated_at"]}
    course = alice.patch(path, headers=ALICE, json={**before, "title": "改名", "note_ids": [
        one["id"], two["id"], three["id"],
    ]}).json()
    assert course["title"] == "改名"
    assert alice.patch(path, headers=ALICE, json=before).status_code == 409
    assert alice.delete(path, headers=ALICE, params=before).status_code == 409
    a, b, c = (l["id"] for l in course["lessons"])
    lesson = path + "/lessons/"
    assert bob.put(lesson + a, headers=BOB, json={"current": True}).status_code == 404
    assert alice.put(lesson + "missing", headers=ALICE, json={"current": True}).status_code == 404
    assert alice.put(lesson + a, headers=ALICE, json={"completed": "true"}).status_code == 422
    data = {"current": True, "completed": True}
    course = alice.put(lesson + b, headers=ALICE, json=data).json()
    assert course["last_lesson_id"] == b and course["lessons"][1]["completed"]
    assert alice.put(lesson + b, headers=ALICE, json=data).json() == course
    version = {"expected_updated_at": course["updated_at"]}
    for bad in [[a, a], ["missing"]]:
        assert alice.patch(path, headers=ALICE, json={**version, "order": bad}).status_code == 409
    course = alice.patch(path, headers=ALICE, json={**version, "order": [c, b]}).json()
    assert [l["title"] for l in course["lessons"]] == ["丙", "乙"]
    assert course["lessons"][1]["completed"] and course["last_lesson_id"] == b
    remove_note(alice, two)
    course = alice.get(path, headers=ALICE).json()
    assert course["last_lesson_id"] is None and [l["id"] for l in course["lessons"]] == [c]
    course = alice.put(lesson + c, headers=ALICE, json={"current": True}).json()
    assert alice.delete(path, headers=ALICE, params={"expected_updated_at": course["updated_at"]}).status_code == 204
    assert alice.get(path, headers=ALICE).status_code == 404
    assert {n["id"] for n in alice.get("/api/notes").json()} == {one["id"], three["id"]}
    with closing(connect()) as db:
        assert db.execute("SELECT count(*) FROM course_lessons").fetchone()[0] == 0


def test_public_catalog_only_matches_own_full_notes_and_sync_appends(clients, monkeypatch):
    alice, bob, _ = clients
    lookup = AsyncMock(return_value=("公开课程", (P1, P2, P2)))
    monkeypatch.setattr(bilibili, "course_catalog", lookup)
    note(bob, "别人的第一讲", BOB, f"视频来源：<{URL}>")
    clipped = note(alice, "第一讲摘录", content=f"视频来源：<{URL}>")
    with closing(connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (clipped["id"],)).fetchone()[0]
        video = bilibili.Video("原始视频", URL, 300)
        note_sources.save(db, owner, clipped["id"], video, "[00:00:05] 片段", "captions", "course",
                          selection="[[0,60]]")
    second = note(alice, "第二讲", content=f"视频来源：<{P2.url}>")
    path, course = create(alice, url=BV)
    assert course["url"] == URL and course["title"] == "公开课程"
    assert [lesson["note_id"] for lesson in course["lessons"]] == [None, second["id"]]
    assert [lesson["url"] for lesson in course["lessons"]] == [URL, P2.url]
    old = note(alice, "第一讲旧版", content=f"视频来源：<{URL}?p=1>")
    new = note(alice, "第一讲新版", content=f"视频来源：<{URL}>")
    current = alice.get(path, headers=ALICE).json()
    assert current["lessons"][0]["note_id"] == new["id"]
    body = {"primary": True, "expected_primary_id": None, "expected_updated_at": old["updated_at"]}
    assert alice.put("/api/notes/" + old["id"] + "/primary", json=body, headers=ALICE).status_code == 204
    active = alice.get(path, headers=ALICE).json()
    assert active["lessons"][0]["note_id"] == old["id"]
    assert active["sources_version"] != current["sources_version"]
    key = active["lessons"][0]["id"]
    alice.put(path + "/lessons/" + key, headers=ALICE, json={"completed": True})
    lookup.return_value = ("新目录", (P2, P1, OTHER))
    synced = alice.post(path + "/sync", headers=ALICE).json()
    assert [l["title"] for l in synced["lessons"]] == ["引言", "概念", "实践"]
    assert synced["lessons"][0]["id"] == key and synced["lessons"][0]["completed"]
    assert alice.post(path + "/sync", headers=ALICE).json() == synced
    remove_note(alice, old)
    assert alice.get(path, headers=ALICE).json()["lessons"][0]["note_id"] == new["id"]
    remove_note(alice, new)
    assert alice.get(path, headers=ALICE).json()["lessons"][0]["note_id"] is None
    # A manual course can explicitly pin an excerpt, even if it is not a whole-video match.
    _, manual = create(alice, title="手动", note_ids=[clipped["id"]])
    assert manual["lessons"][0]["note_id"] == clipped["id"]
    assert len(alice.get(API, headers=ALICE).json()) == 2


def test_catalog_failure_and_limits_do_not_change_existing_course(clients, monkeypatch):
    alice = clients[0]
    lookup = AsyncMock(return_value=("课程", (P1,)))
    monkeypatch.setattr(bilibili, "course_catalog", lookup)
    path, course = create(alice, url=URL)
    monkeypatch.setattr(courses, "MAX_LESSONS", 1)
    lookup.return_value = ("课程", (P1, P2))
    assert alice.post(path + "/sync", headers=ALICE).status_code == 422
    lookup.side_effect = bilibili.VideoError("仅支持公开课时")
    failed = alice.post(path + "/sync", headers=ALICE)
    assert failed.status_code == 422 and failed.json()["detail"] == "仅支持公开课时"
    assert alice.get(path, headers=ALICE).json() == course
