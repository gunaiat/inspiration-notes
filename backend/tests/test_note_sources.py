"""Account-isolated video sources in the temporary SQLite database."""

from contextlib import closing

from fastapi import HTTPException
import pytest

from app import bilibili, note_sources, notes
from app.database import connect

ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}
URL = "https://www.bilibili.com/video/BV1xx411c7mD/?p=2"
VIDEO = bilibili.Video(
    "课程 · P2", URL + "&tracking=private-tracker", 246,
    audio_url="https://cdn.bilivideo.com/audio?token=private-token",
)
TEXT = "[00:00:00] 开场\n[00:03:20] 例题"


def link_task(client, note_id):
    task = client.post("/api/tasks", json={"url": URL}).json()
    with closing(connect()) as db, db:
        db.execute(
            "UPDATE tasks SET status='completed', title=?, template_id='course', note_id=? WHERE id=?",
            (VIDEO.title, note_id, task["id"]),
        )
    return "/api/tasks/" + task["id"]


def test_source_survives_edits_and_task_deletion_until_note_is_deleted(clients):
    alice, bob, guest = clients
    with closing(notes._connect()) as db, db:
        owner = db.execute("SELECT id FROM auth_users WHERE email='alice@example.com'").fetchone()[0]
        note = notes.insert_note(db, notes.NoteInput(title="课程摘要", content="笔记正文"), owner)
        note_sources.save(db, owner, note.id, VIDEO, TEXT, "asr", "course")
    task_path = link_task(alice, note.id)
    path = "/api/notes/" + note.id
    source_path = path + "/source"
    for client, headers, status in (
        (guest, ALICE, 401), (bob, BOB, 404), (alice, BOB, 409), (alice, {}, 422),
        (alice, {**ALICE, "Origin": "https://attacker.example"}, 403),
    ):
        response = client.get(source_path, headers=headers)
        assert response.status_code == status and "例题" not in response.text
    expected = {
        "url": URL, "title": VIDEO.title, "duration": VIDEO.duration,
        "transcript": TEXT, "kind": "asr", "template_id": "course",
    }
    response = alice.get(source_path, headers=ALICE)
    assert response.headers["Cache-Control"] == "no-store" and response.json() == expected
    metadata = note_sources.get(owner, note.id, include_transcript=False)
    assert metadata.model_dump() == {**expected, "transcript": ""}
    assert alice.get("/api/notes").json() == [note.model_dump()]
    with closing(connect()) as db:
        data = "\n".join(db.iterdump())
        assert "private-tracker" not in data and "private-token" not in data

    assert alice.delete(task_path, headers=ALICE).status_code == 204
    updated = alice.put(path, headers=ALICE, json={
        "title": "改名", "content": "更新后的内容", "expected_updated_at": note.updated_at,
    }).json()
    assert alice.delete(path, headers=ALICE, params={"expected_updated_at": note.updated_at}).status_code == 409
    assert alice.get(source_path, headers=ALICE).json() == expected
    assert alice.delete(path, headers=ALICE, params={"expected_updated_at": updated["updated_at"]}).status_code == 204
    assert alice.get(source_path, headers=ALICE).status_code == 404
    with closing(connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM note_sources").fetchone()[0] == 0


def test_source_write_checks_owner_and_rolls_back_with_note():
    with closing(notes._connect()) as db:
        note = notes.insert_note(db, notes.NoteInput(title="临时笔记", content="正文"), "one")
        with pytest.raises(HTTPException) as exc:
            note_sources.save(db, "two", note.id, VIDEO, TEXT, "captions", "review")
        assert exc.value.status_code == 404
        note_sources.save(db, "one", note.id, VIDEO, TEXT, "captions", "review")
        db.rollback()
    with closing(connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 0
        assert "例题" not in "\n".join(db.iterdump())


def test_old_database_requires_import_before_recognising_source_header(clients):
    alice, bob, _ = clients
    path = "/api/notes/old/source"
    with closing(connect()) as db, db:
        db.execute("CREATE TABLE notes (id TEXT PRIMARY KEY, title TEXT, content TEXT, created_at TEXT, updated_at TEXT)")
        db.execute(
            "INSERT INTO notes VALUES ('old', '旧标题', ?, '2025', '2025')",
            (f"视频来源：<{URL}>\r\n\r\n正文",),
        )
    assert alice.get(path, headers=ALICE).status_code == 404
    assert alice.post("/api/notes/import-legacy", headers=ALICE).json() == {"imported": 1}
    assert alice.get(path, headers=ALICE).json() == {
        "url": URL, "title": "旧标题", "kind": "legacy", "duration": 0, "transcript": "", "template_id": "",
    }
    assert bob.get(path, headers=BOB).status_code == 404


def test_legacy_reader_links_are_normalised_before_playback(clients):
    alice = clients[0]
    for link, canonical in (
        ("av12345", "av12345/"), ("av12345?p=3", "av12345/?p=3"), ("BV1xx411c7mD?p=2", "BV1xx411c7mD/?p=2"),
    ):
        content = f"视频来源：<https://www.bilibili.com/video/{link}>\n\n正文"
        note = alice.post("/api/notes", json={"title": "旧笔记", "content": content}).json()
        source = alice.get(f"/api/notes/{note['id']}/source", headers=ALICE).json()
        assert source["url"] == "https://www.bilibili.com/video/" + canonical
        assert source["kind"] == "legacy" and source["transcript"] == ""


def test_legacy_linked_task_must_belong_to_note_owner(clients):
    alice, bob, _ = clients
    note = alice.post("/api/notes", json={"title": "课程", "content": "已删除来源行"}).json()
    path = f"/api/notes/{note['id']}/source"
    link_task(bob, note["id"])
    assert alice.get(path, headers=ALICE).json() is None
    assert bob.get(path, headers=BOB).status_code == 404
    link_task(alice, note["id"])
    assert alice.get(path, headers=ALICE).json() == {
        "url": URL, "title": VIDEO.title, "kind": "legacy", "duration": 0, "transcript": "", "template_id": "course",
    }


def test_ordinary_notes_and_misleading_headers_have_no_source(clients):
    alice = clients[0]
    for content in (
        "随笔", f"正文\n视频来源：<{URL}>", f"视频来源：<{URL}> 其他内容",
        f"视频来源：<{URL.replace('.com/', '.com.example/')}>", f"视频来源：<{URL}&token=secret>",
        f"视频来源：<{URL.replace('p=2', 'p=0')}>", "视频来源：<https://b23.tv/demo>",
        "视频来源：<https://www.bilibili.com/video/av0>", "视频来源：<https://www.bilibili.com/video/av1?p=2&p=4>",
    ):
        note = alice.post("/api/notes", json={"title": "普通笔记", "content": content}).json()
        response = alice.get(f"/api/notes/{note['id']}/source", headers=ALICE)
        assert response.status_code == 200 and response.json() is None
        assert response.headers["Cache-Control"] == "no-store"
