"""Check membership revisions, streaming, and quota reservation with a fake provider."""

from contextlib import closing
import json

import pytest

from app import ai_usage, bailian, courses_summary, note_chat
from app.database import connect

ALICE = {"X-Expected-Account": "alice@example.com", "X-Expected-Model-Version": "0"}
BOB = {**ALICE, "X-Expected-Account": "bob@example.com"}
API = "/api/courses"
STATUS = "/api/ai/status"
KEY = "system-test-only"
SUMMARY = "## 复习 [00:00:01]\n\n术语辨析。"


@pytest.fixture(autouse=True)
def calls(monkeypatch):
    requests = []

    async def generate(key, model, url, prompt, source, max_tokens):
        requests.append((key, model, url, prompt, source))
        yield {"type": "delta", "text": SUMMARY}
        yield {"type": "done", "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}}

    monkeypatch.setenv("DASHSCOPE_API_KEY", KEY)
    monkeypatch.setenv("INSPIRATION_AI_MODEL", "course-test")
    monkeypatch.setattr(bailian, "_completion", generate)
    return requests


def note(client, title="章节标题", content="章节内容"):
    return client.post("/api/notes", headers=ALICE, json={"title": title, "content": content}).json()


def create(client, *notes):
    payload = {"title": "复习材料", "note_ids": [n["id"] for n in notes]}
    course = client.post(API, headers=ALICE, json=payload).json()
    return API + "/" + course["id"], course


def send(client, course, headers=ALICE):
    return client.post(API + "/" + course["id"] + "/summary", headers=headers, json={
        "expected_updated_at": course["updated_at"], "expected_sources": course["sources_version"],
    })


def events(response):
    assert response.is_success, response.text
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert response.headers["cache-control"] == "no-store"
    assert KEY not in response.text
    return [json.loads(line) for line in response.text.splitlines()]


def test_summary_creates_new_private_note_and_preserves_previous(clients, calls):
    alice, bob, _ = clients
    first = note(alice, "第一课", "视频来源：<https://www.bilibili.com/video/BV1xx411c7mD/>\n\n术语")
    last = note(alice, "第三课", "用法")
    note(alice, "不在课程中", "私密内容")
    path, course = create(alice, first, note(alice, "空笔记", "  "), last)
    assert send(bob, course, BOB).status_code == 404
    delta, done = events(send(alice, course))
    assert delta == {"type": "delta", "text": SUMMARY} and done["type"] == "done"
    assert calls[0][:3] == (KEY, "course-test", None)
    assert all(section in calls[0][3] for section in ("代码", "易错点", "复习提纲", "自测题", "表格", "答案"))
    assert calls[0][-1] == {"course": "复习材料", "lessons": [(1, "第一课", "术语"), (3, "第三课", "用法")]}
    saved = alice.get("/api/notes/" + done["note_id"]).json()
    assert saved["title"] == "复习材料 · 课程总结" and saved["model"] == "course-test"
    assert saved["content"] == "## 复习\n\n术语辨析。"
    assert alice.get("/api/notes/" + first["id"]).json() == first
    assert bob.get("/api/notes/" + done["note_id"]).status_code == 404
    status = alice.get(STATUS).json()
    assert status["calls"] == 1 and status["total_tokens"] == 13
    assert bob.get(STATUS).json()["calls"] == 0
    assert send(alice, course).status_code == 409
    after = alice.get(path, headers=ALICE).json()
    assert after["summary_note_id"] == done["note_id"] and len(after["lessons"]) == 3
    latest = events(send(alice, after))[-1]["note_id"]
    assert latest != saved["id"]
    newest = alice.get(path, headers=ALICE).json()
    assert newest["summary_note_id"] == latest
    assert alice.delete(path, headers=ALICE, params={"expected_updated_at": newest["updated_at"]}).status_code == 204
    assert alice.get("/api/notes/" + saved["id"]).json() == saved and alice.get("/api/notes/" + latest).is_success


def test_long_sections_keep_all_chapters_and_sample_tail(clients, calls):
    alice = clients[0]
    notes = [note(alice, str(i), "首" + "内容" * 30000 + "尾") for i in range(20)]
    notes.insert(1, note(alice, "短课", "短课完整保留"))
    _, course = create(alice, *notes)
    assert events(send(alice, course))[-1]["type"] == "done"
    assert len(calls) == 1
    rows = calls[0][-1]["lessons"]
    assert [row[1] for row in rows] == [n["title"] for n in notes]
    assert rows[1][2] == "短课完整保留"
    assert sum(len(row[2]) for row in rows) <= courses_summary._TEXT_LIMIT
    assert all(text.startswith("首") and text.endswith("尾") and "…" in text
               for i, _, text in rows if i != 2)


def test_no_charge_for_empty_stale_or_duplicate_request(clients, calls, monkeypatch):
    alice = clients[0]
    assert send(alice, create(alice)[1]).status_code == 422
    assert send(alice, create(alice, note(alice, content=""))[1]).status_code == 422
    item = note(alice)
    path, course = create(alice, item)
    edit = {"title": item["title"], "content": "修改过的内容", "expected_updated_at": item["updated_at"]}
    assert alice.put("/api/notes/" + item["id"], headers=ALICE, json=edit).is_success
    assert send(alice, course).status_code == 409
    updated = alice.get(path, headers=ALICE).json()
    assert updated["updated_at"] == course["updated_at"]
    assert updated["sources_version"] != course["sources_version"]
    with closing(connect()) as db:
        owner = db.execute("SELECT owner_id FROM courses WHERE id=?", (course["id"],)).fetchone()[0]
    key = (owner, "course:" + course["id"])
    note_chat._reserve(key)
    try:
        assert send(alice, updated).status_code == 409
    finally:
        note_chat._release(key)
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    assert send(alice, updated).status_code == 503
    assert not calls and alice.get(STATUS).json()["calls"] == 0


def test_personal_model_and_limits(clients, calls):
    alice = clients[0]
    path, course = create(alice, note(alice))
    config = {"version": 0, "enabled": True, "provider": "custom", "base_url": "https://model.example.com/v1",
              "model": "private-summary", "api_key": "private-model-key"}
    assert alice.put("/api/me/model", headers=ALICE, json=config).is_success
    with closing(connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM courses WHERE id=?", (course["id"],)).fetchone()[0]
        ai_usage.ensure_tables(db)
        ai_usage.set_limit(db, owner, 1)
    assert send(alice, course).status_code == 409
    new_headers = {**ALICE, "X-Expected-Model-Version": "1"}
    done = events(send(alice, course, new_headers))[-1]
    assert alice.get("/api/notes/" + done["note_id"]).json()["model"] == config["model"]
    assert send(alice, alice.get(path, headers=ALICE).json(), new_headers).status_code == 429
    assert len(calls) == 1 and calls[0][:3] == (config["api_key"], config["model"], config["base_url"])


@pytest.mark.parametrize("case", ["exception", "truncated", "deleted", "changed", "empty"])
def test_partial_or_stale_summary_is_not_saved(clients, monkeypatch, case):
    alice = clients[0]
    item = note(alice)
    path, course = create(alice, item)

    async def interrupted(*args):
        yield {"type": "delta", "text": "" if case == "empty" else "不可保存的半篇"}
        if case == "exception":
            raise RuntimeError(KEY)
        if case == "truncated":
            return
        if case in ("deleted", "changed"):
            with closing(connect()) as db, db:
                if case == "deleted":
                    db.execute("DELETE FROM courses WHERE id=?", (course["id"],))
                else:
                    db.execute("UPDATE notes SET updated_at='changed' WHERE id=?", (item["id"],))
        yield {"type": "done", "usage": None}

    monkeypatch.setattr(bailian, "_completion", interrupted)
    assert events(send(alice, course))[-1]["type"] == "error"
    assert [n["id"] for n in alice.get("/api/notes").json()] == [item["id"]]
    if case != "deleted":
        assert alice.get(path, headers=ALICE).json()["summary_note_id"] is None
    assert alice.get(STATUS).json()["calls"] == 1
