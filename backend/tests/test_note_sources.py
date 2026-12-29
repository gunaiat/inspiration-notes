"""Account-isolated video sources in the temporary SQLite database."""

from contextlib import closing

from fastapi import HTTPException
import pytest

from app import bilibili, note_sources, notes, video_jobs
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


def test_note_deletion_requires_current_version_and_does_not_match_other_tasks_by_url(clients):
    alice, bob, _ = clients
    initial = {"title": "同一个视频", "content": "原文"}
    note = alice.post("/api/notes", json=initial).json()
    path = "/api/notes/" + note["id"]
    task = link_task(alice, note["id"])
    another = alice.post("/api/notes", json=initial).json()
    retained = link_task(alice, another["id"])
    foreign = link_task(bob, note["id"])  # Even a stale cross-account reference must remain untouched.

    version = {"expected_updated_at": note["updated_at"]}
    assert bob.delete(path, headers=BOB, params=version).status_code == 404
    edited = alice.put(path, headers=ALICE, json={**initial, **version, "content": "修改"}).json()
    assert alice.delete(path, headers=ALICE, params=version).status_code == 409
    assert alice.get(task).status_code == 200
    assert alice.delete(path, headers=ALICE, params={"expected_updated_at": edited["updated_at"]}).status_code == 204
    assert alice.get(task).status_code == 404
    assert alice.get("/api/tasks").json() == [alice.get(retained).json()]
    assert alice.get("/api/notes").json() == [another]
    assert bob.get(foreign).status_code == 200


def test_legacy_deleted_markers_hidden_immediately_and_purged_on_restart(clients):
    alice = clients[0]
    marker = "笔记已删除"
    note_id = alice.post("/api/notes", json={"title": "保留", "content": ""}).json()["id"]
    with closing(connect()) as db, db:
        owner = db.execute("SELECT id FROM auth_users WHERE email='alice@example.com'").fetchone()[0]
        db.executemany(
            """INSERT INTO tasks (id, status, message, note_id, owner_id, url, created_at) VALUES (?,?,?,?,?,?,?)""",
            [(*item, owner, URL, "2026-01-01") for item in (
                ("deleted", "completed", marker, None),
                ("kept", "completed", marker, note_id),
                ("unknown", "completed", None, None),
                ("cancelled", "cancelled", None, None),
                ("failed", "failed", marker, None),
                ("bookmark", "awaiting_integration", None, None),
            )],
        )
        db.execute("INSERT INTO video_progress(task_id) VALUES ('deleted')")
        db.execute("INSERT INTO video_checkpoints VALUES ('deleted', 'request', 0, x'01')")
    kept = {"kept", "unknown", "cancelled", "failed", "bookmark"}
    assert {task["id"] for task in alice.get("/api/tasks").json()} == kept
    assert alice.get("/api/tasks/deleted").status_code == 404
    video_jobs._recover()
    with closing(connect()) as db:
        assert {row["id"] for row in db.execute("SELECT id FROM tasks")} == kept
        assert not db.execute("SELECT 1 FROM video_progress WHERE task_id='deleted'").fetchone()
        assert not db.execute("SELECT 1 FROM video_checkpoints WHERE task_id='deleted'").fetchone()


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
        "transcript": TEXT, "kind": "asr", "template_id": "course", "precise": False, "version": 0,
        "detail": None, "prompt_version": None, "timestamps": False, "selection": "",
    }
    response = alice.get(source_path, headers=ALICE)
    assert response.headers["Cache-Control"] == "no-store" and response.json() == expected
    metadata = note_sources.get(owner, note.id, include_transcript=False)
    assert metadata.model_dump() == {**expected, "transcript": ""}
    assert alice.get("/api/notes").json() == [note.model_dump(exclude_none=True)]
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
        "precise": False, "version": 0, "detail": None, "prompt_version": None, "timestamps": False, "selection": "",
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
        "precise": False, "version": 0, "detail": None, "prompt_version": None, "timestamps": False, "selection": "",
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


def test_edit_one_cue_keeps_time_and_note_body_and_rejects_stale_or_foreign_writes(clients):
    alice, bob, guest = clients
    transcript = "[00:00:23] 结尾\n[00:00:03] 同秒\n[00:00:03] 错别字\n换行内容"
    with closing(notes._connect()) as db, db:
        owner = db.execute("SELECT id FROM auth_users WHERE email='alice@example.com'").fetchone()[0]
        note = notes.insert_note(db, notes.NoteInput(title="测试", content="整理后的正文"), owner)
        note_sources.save(db, owner, note.id, VIDEO, transcript, "asr", "course", precise=True)
    path = f"/api/notes/{note.id}/source"
    before = alice.get(path, headers=ALICE).json()
    assert before["precise"] is True and before["version"] == 0
    payload = {"index": 1, "text": "  校正结果  ", "expected_version": 0}
    for client, headers, status in (
        (bob, BOB, 404), (guest, ALICE, 401), (alice, BOB, 409), (alice, {}, 422),
        (alice, {**ALICE, "Origin": "https://attacker.example"}, 403),
    ):
        res = client.patch(path, json=payload, headers=headers)
        assert res.status_code == status and "错别字" not in res.text and "校正结果" not in res.text
    for changes in (
        {"index": -1}, {"index": True}, {"index": 3}, {"expected_version": "0"}, {"url": "private"},
        {"text": " "}, {"text": "\n[00:03:00] 伪造"}, {"text": "内容[00:07]"}, {"text": "一\r二"},
        {"text": "一\u2028二"},
        {"text": "字" * (bilibili.MAX_TRANSCRIPT_CHARS - 10)},
    ):
        res = alice.patch(path, json={**payload, **changes}, headers=ALICE)
        assert res.status_code == 422 and "校正结果" not in res.text and "伪造" not in res.text
    assert alice.get(path, headers=ALICE).json() == before
    res = alice.patch(path, json=payload, headers=ALICE)
    expected = {**before, "version": 1, "transcript": "[00:00:23] 结尾\n[00:00:03] 同秒\n[00:00:03] 校正结果"}
    assert res.status_code == 200 and res.json() == expected
    assert res.headers["Cache-Control"] == "no-store"
    assert alice.patch(path, json=payload, headers=ALICE).status_code == 409
    assert note_sources.get(owner, note.id).model_dump() == expected
    assert alice.get(f"/api/notes/{note.id}").json() == note.model_dump(exclude_none=True)
    res = alice.patch(path, json={**payload, "index": 2, "expected_version": 1}, headers=ALICE)
    assert res.json()["transcript"] == "[00:00:23] 校正结果\n[00:00:03] 同秒\n[00:00:03] 校正结果"


def test_migrate_original_sources_table_and_correct_caption(clients):
    alice = clients[0]
    note = alice.post("/api/notes", json={"title": "课程", "content": "正文"}).json()
    path = f"/api/notes/{note['id']}/source"
    with closing(connect()) as db, db:
        db.execute("""CREATE TABLE note_sources (
            note_id TEXT PRIMARY KEY REFERENCES notes(id) ON DELETE CASCADE, owner_id TEXT NOT NULL,
            url TEXT, title TEXT, duration INTEGER, transcript TEXT, kind TEXT, template_id TEXT)""")
        db.execute(
            """INSERT INTO note_sources SELECT id, owner_id, ?, title, 240, ?, 'captions', 'course'
               FROM notes WHERE id=?""", (URL, TEXT, note["id"]),
        )
    old = alice.get(path, headers=ALICE).json()
    assert old["version"] == 0 and old["precise"] is False and old["transcript"] == TEXT
    res = alice.patch(path, headers=ALICE, json={"index": 0, "text": "前言", "expected_version": 0})
    assert res.json()["transcript"] == "[00:00:00] 前言\n[00:03:20] 例题"
