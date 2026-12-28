"""Compare and restore only the current account's notes with an isolated SQLite database."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from time import monotonic, sleep
from unittest.mock import AsyncMock, Mock

import pytest

from app import bailian, bilibili, note_sources, notes, video_jobs

ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}
VIDEO = "https://www.bilibili.com/video/BV1xx411c7mD/"


def create(client, title="标题", content="初稿"):
    note = client.post("/api/notes", json={"title": title, "content": content})
    assert note.status_code == 201, note.text
    return note.json()


def path(note):
    return "/api/notes/" + note["id"]


def edit(client, note, **changes):
    return client.put(path(note), headers=ALICE, json={
        "title": note["title"], "content": note["content"], "expected_updated_at": note["updated_at"], **changes,
    })


def versions(client, note, account=ALICE):
    response = client.get(path(note) + "/versions", headers=account)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def primary(client, note, previous=None, *, enabled=True, account=ALICE):
    return client.put(path(note) + "/primary", headers=account, json={
        "primary": enabled, "expected_updated_at": note["updated_at"], "expected_primary_id": previous,
    })


def test_history_only_on_changes_and_restore_is_reversible(clients):
    alice = clients[0]
    original = create(alice, content="# 原始标题\n\n保留换行和空格  \n")
    assert edit(alice, original).json() == original
    assert versions(alice, original)["history"] == []
    assert primary(alice, original).status_code == 422
    second = edit(alice, original, title="改标题").json()
    third = edit(alice, second, content="改正文").json()
    assert edit(alice, second, content="旧页面").status_code == 409
    response = versions(alice, third)
    assert [v["id"] for v in response["versions"]] == [original["id"]]
    assert response["versions"][0]["url"] is None
    assert response["versions"][0]["total_tokens"] is None
    recent, first = response["history"]
    assert all("content" not in row for row in response["history"] + response["versions"])
    assert recent["title"] == second["title"] and recent["updated_at"] == second["updated_at"]
    revision = path(original) + "/versions/" + first["id"]
    assert alice.get(revision, headers=ALICE).json() == {**first, "content": original["content"]}
    restore = revision + "/restore"
    assert alice.post(restore, headers=ALICE, json={"expected_updated_at": second["updated_at"]}).status_code == 409
    assert versions(alice, third) == response
    restored = alice.post(restore, headers=ALICE, json={"expected_updated_at": third["updated_at"]}).json()
    assert restored["updated_at"] > third["updated_at"]
    assert restored == {**original, "updated_at": restored["updated_at"]}
    newest, *others = versions(alice, restored)["history"]
    assert others == [recent, first]
    assert newest["updated_at"] == third["updated_at"]
    undo = path(restored) + "/versions/" + newest["id"] + "/restore"
    undone = alice.post(undo, headers=ALICE, json={"expected_updated_at": restored["updated_at"]}).json()
    assert undone == {**third, "updated_at": undone["updated_at"]}


def test_versions_require_account_and_cannot_be_read_or_restored_between_notes(clients):
    alice, bob, guest = clients
    original = create(alice, content="private-body")
    changed = edit(alice, original, content="new").json()
    other = create(alice)
    listing = path(original) + "/versions"
    sid = versions(alice, changed)["history"][0]["id"]
    assert guest.get(listing, headers=ALICE).status_code == 401
    assert alice.get(listing).status_code == 422
    assert alice.get(listing, headers=BOB).status_code == 409
    assert alice.get(listing, headers={**ALICE, "Origin": "https://example.org"}).status_code == 403
    assert bob.get(listing, headers=BOB).status_code == 404
    assert primary(bob, changed, account=BOB).status_code == 404
    for client, headers, target in ((bob, BOB, changed), (alice, ALICE, other)):
        snapshot = path(target) + "/versions/" + sid
        result = client.get(snapshot, headers=headers)
        assert result.status_code == 404 and "private-body" not in result.text
        result = client.post(snapshot + "/restore", headers=headers, json={"expected_updated_at": target["updated_at"]})
        assert result.status_code == 404 and "private-body" not in result.text
    invalid = alice.post(listing + "/" + sid + "/restore", headers=ALICE, json={"content": "private-input"})
    assert invalid.status_code == 422 and "private-input" not in invalid.text


def test_history_is_bounded_and_stale_saves_do_not_create_duplicate_snapshots(clients):
    alice = clients[0]
    note = create(alice)
    with ThreadPoolExecutor(max_workers=2) as pool:
        saves = list(pool.map(lambda value: edit(alice, note, content=value), ["并发编辑一", "并发编辑二"]))
    assert sorted(s.status_code for s in saves) == [200, 409]
    initial = versions(alice, note)["history"]
    assert len(initial) == 1
    note = next(s.json() for s in saves if s.status_code == 200)
    for i in range(50):
        note = edit(alice, note, content=str(i)).json()
    retained = versions(alice, note)["history"]
    assert len(retained) == 50
    assert initial[0] not in retained
    assert alice.get(path(note) + "/versions/" + initial[0]["id"], headers=ALICE).status_code == 404


def test_primary_is_scoped_to_account_video_and_part_and_uses_optimistic_checks(clients):
    alice, bob, _ = clients
    old = create(alice, content=f"视频来源：<{VIDEO[:-1]}>\n旧版")
    current = create(alice, content=f"视频来源：<{VIDEO}?p=1>\n新版")
    p2 = create(alice, content=f"视频来源：<{VIDEO}?p=2>\n第二讲")
    other = create(bob, title="其他用户", content=f"视频来源：<{VIDEO}>")
    assert primary(alice, old).status_code == 204
    assert primary(alice, p2).status_code == 204
    assert primary(bob, other, account=BOB).status_code == 204
    assert primary(alice, current).status_code == 409
    assert primary(alice, current, old["id"], enabled=False).status_code == 409
    group = versions(alice, current)["versions"]
    assert [(item["id"], item["primary"]) for item in group] == [(current["id"], False), (old["id"], True)]
    assert all(item["url"] == VIDEO for item in group)
    assert primary(alice, current, old["id"]).status_code == 204
    assert primary(alice, old, old["id"]).status_code == 409
    assert primary(alice, current, current["id"], enabled=False).status_code == 204
    assert not any(item["primary"] for item in versions(alice, old)["versions"])
    assert primary(alice, old).status_code == 204
    assert {item["id"] for item in alice.get("/api/organization", headers=ALICE).json()["items"] if item["primary"]} == {
        old["id"], p2["id"],
    }
    renamed = edit(alice, old, title="标题修订").json()
    assert primary(alice, old, old["id"], enabled=False).status_code == 409
    edited = edit(alice, renamed, content="来源已移除").json()
    assert versions(alice, edited)["versions"][0]["primary"] is False
    assert primary(alice, current).status_code == 204
    assert versions(alice, p2)["versions"][0]["primary"]
    assert [item["id"] for item in versions(bob, other, BOB)["versions"]] == [other["id"]]


def test_legacy_links_match_library_groups_and_do_not_keep_primary_when_moved(clients):
    alice = clients[0]
    mobile = VIDEO.replace("www.", "m.") + "?share=" + "a" * 180 + "&p=2"
    imported = create(alice, content=f"视频来源：<{mobile}>\r\n说明")
    linked = create(alice, content=f"视频来源：<{VIDEO}?p=2>")
    similar = create(alice, content=f"视频来源：<{VIDEO.replace('www.', 'www.example.org/')}?p=2>")
    assert primary(alice, imported).status_code == 204
    group = versions(alice, linked)["versions"]
    assert [(v["id"], v["primary"]) for v in group] == [(linked["id"], False), (imported["id"], True)]
    assert primary(alice, similar).status_code == 422
    changed = edit(alice, imported, content=f"视频来源：<{VIDEO}?p=3>").json()
    assert not versions(alice, changed)["versions"][0]["primary"]
    assert primary(alice, linked).status_code == 204
    assert primary(alice, changed).status_code == 204


@pytest.mark.parametrize("remove_first", [True, False])
def test_existing_source_and_task_are_migrated_without_inventing_missing_usage(clients, remove_first):
    alice = clients[0]
    note = create(alice)
    t = alice.post("/api/tasks", json={"url": VIDEO}).json()
    with closing(notes._connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (note["id"],)).fetchone()[0]
        db.execute(
            "UPDATE tasks SET note_id=?,status='completed',note_type='课程笔记',model='previous-model' WHERE id=?",
            (note["id"], t["id"]),
        )
        note_sources.save(db, owner, note["id"], bilibili.Video("课程", VIDEO, 50), "字幕", "asr", "course")
    if remove_first:
        assert alice.delete("/api/tasks/" + t["id"]).status_code == 204
    item = versions(alice, note)["versions"][0]
    assert item["template_id"] == "course" and item["model"] == "previous-model"
    assert item["cached"] is None and item["total_tokens"] is None
    assert item["detail"] is None and item["prompt_version"] is None
    if not remove_first:
        assert alice.delete("/api/tasks/" + t["id"]).status_code == 204
    assert versions(alice, note)["versions"] == [item]


@pytest.mark.parametrize("bulk", [False, True])
def test_generation_usage_cache_and_history_survive_task_removal_until_note_is_deleted(clients, monkeypatch, bulk):
    alice = clients[0]

    async def generate(**kwargs):
        yield {"type": "delta", "text": "# 课程\n\n要点"}
        yield {"type": "done", "usage": {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 14}}

    monkeypatch.setenv("DASHSCOPE_API_KEY", "fake-for-local-test")
    monkeypatch.setenv("INSPIRATION_AI_MODEL", "local-test-model")
    monkeypatch.setattr(bilibili, "resolve", AsyncMock(return_value=bilibili.Video("课程", VIDEO, 15, transcript="原文")))
    monkeypatch.setattr(bailian, "stream", Mock(side_effect=generate))
    request = {"url": VIDEO, "note_type": "详细笔记", "template_id": "detailed", "template": "详细课程",
               "detail": "deep", "prompt_version": 3}
    # Create metadata storage before either job so this exercises the completion hook.
    assert alice.get("/api/organization", headers=ALICE).is_success
    selected = []
    for i in range(2):
        job = alice.post("/api/tasks/generate", headers=ALICE, json=request)
        assert job.status_code == 202, job.text
        task_id = job.json()["id"]
        task_path = "/api/tasks/" + task_id
        deadline = monotonic() + 6
        while monotonic() < deadline and task_id in video_jobs._jobs:
            sleep(0.02)
        task = alice.get(task_path).json()
        assert task["status"] == "completed", task
        note = alice.get("/api/notes/" + task["note_id"]).json()
        assert alice.delete(task_path).status_code == 204
        item = versions(alice, note)["versions"][0]
        assert item["url"] == VIDEO and item["total_tokens"] == (0 if i else 14)
        assert item["cached"] is bool(i) and not item["usage_incomplete"]
        assert item["model"] == "local-test-model" and item["note_type"] == "详细笔记"
        assert item["detail"] == "deep" and item["prompt_version"] == 3
        if not i:
            assert primary(alice, note).status_code == 204
        updated = edit(alice, note, content="更新").json()
        assert versions(alice, updated)["versions"][0]["primary"] is (i == 0)
        selected.append({"id": updated["id"], "expected_updated_at": updated["updated_at"], "revision": 0})
    assert bailian.stream.call_count == 1
    assert len(versions(alice, note)["versions"]) == 2
    if bulk:
        assert alice.post("/api/organization/delete", headers=ALICE, json={"notes": selected}).status_code == 204
    else:
        for saved in selected:
            response = alice.delete(path(saved), params={"expected_updated_at": saved["expected_updated_at"]})
            assert response.status_code == 204
    with closing(notes._connect()) as db:
        for table in ("note_primary", "note_generation", "note_revisions"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
