import json
from contextlib import closing

import pytest

from app import ai_usage, bailian, bilibili, note_chat, note_sources
from app.database import connect

URL = "/api/ai/edit"
STATUS = "/api/ai/status"
ALICE = {"X-Expected-Account": "alice@example.com", "X-Expected-Model-Version": "0"}
BOB = {**ALICE, "X-Expected-Account": "bob@example.com"}
DRAFT = {"operation": "polish", "text": "未保存的局部文字"}
KEY = "test-only-secret"


@pytest.fixture(autouse=True)
def requests(monkeypatch):
    calls = []

    async def completion(api_key, model, base_url, prompt, source, max_tokens):
        calls.append((api_key, model, base_url, prompt, source))
        yield {"type": "delta", "text": "建议内容"}
        yield {"type": "done", "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}}

    monkeypatch.setenv("DASHSCOPE_API_KEY", KEY)
    monkeypatch.setattr(bailian, "_completion", completion)
    return calls


def create(alice):
    note = alice.post("/api/notes", headers=ALICE, json={"title": "我的笔记", "content": "未选择的保密内容"}).json()
    return {**DRAFT, "note_id": note["id"], "expected_updated_at": note["updated_at"]}


def send(client, body, headers=ALICE):
    res = client.post(URL, json=body, headers=headers)
    assert res.is_success, res.text
    assert res.headers["cache-control"] == "no-store"
    assert KEY not in res.text
    return [json.loads(line) for line in res.text.splitlines()]


def test_drafts_and_unsaved_changes_are_private_previews(clients, requests):
    alice, bob, _ = clients
    note = create(alice)
    original = alice.get("/api/notes").json()
    for body in [DRAFT, note]:
        delta, done = send(alice, body)
        assert delta == {"type": "delta", "text": "建议内容"}
        assert done["type"] == "done" and done["model"]
        assert requests[-1][-1] == {"text": DRAFT["text"], "instructions": "", "section": False}
    assert alice.get("/api/notes").json() == original
    assert alice.get(STATUS).json()["total_tokens"] == 32
    assert bob.get(STATUS).json()["calls"] == 0
    assert not note_chat._active


def test_owner_scope_model_and_invalid_input_checked_before_charging(clients, requests, monkeypatch):
    alice, bob, guest = clients
    body = create(alice)
    for client, headers, code in [
        (bob, BOB, 404), (guest, ALICE, 401), (alice, BOB, 409),
        (alice, {**ALICE, "Origin": "https://example.org"}, 403),
        (alice, {"X-Expected-Account": "alice@example.com"}, 422),
        (alice, {"X-Expected-Model-Version": "0"}, 422),
        (alice, {**ALICE, "X-Expected-Model-Version": "2"}, 409),
    ]:
        assert client.post(URL, headers=headers, json=body).status_code == code
    for invalid in [
        {"text": " "}, {"text": "a" * 12001}, {"instructions": "a" * 1001}, {"operation": "unknown"},
        {"operation": "custom", "instructions": " "}, {"operation": "rewrite"},
        {"transcript": KEY}, {"expected_source_version": 0}, {"expected_updated_at": None},
        {"operation": "rewrite", "expected_source_version": 0},
    ]:
        response = alice.post(URL, json={**body, **invalid}, headers=ALICE)
        assert response.status_code == 422
        assert DRAFT["text"] not in response.text and KEY not in response.text
    stale = {**body, "expected_updated_at": "old"}
    assert alice.post(URL, json=stale, headers=ALICE).status_code == 409
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    assert alice.post(URL, json=DRAFT, headers=ALICE).status_code == 503
    assert not requests and not note_chat._active
    assert alice.get(STATUS).json()["calls"] == bob.get(STATUS).json()["calls"] == 0


def test_rewrite_only_uses_current_account_corrected_subtitles(clients, requests):
    alice, bob, _ = clients
    note = create(alice)
    video = bilibili.Video("示例视频", "https://www.bilibili.com/video/BV1xx411c7mD/", 20)
    with closing(connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (note["note_id"],)).fetchone()[0]
        note_sources.save(db, owner, note["note_id"], video, "[00:00:01] 旧字幕\n[00:00:07] 示例", "asr", "course")
    path = "/api/notes/" + note["note_id"] + "/source"
    assert alice.patch(path, headers=ALICE, json={"index": 0, "text": "新字幕", "expected_version": 0}).is_success
    params = {**note, "operation": "rewrite", "text": "## 示例\n\n第一节", "section": True, "expected_source_version": 0}
    assert alice.post(URL, json=params, headers=ALICE).status_code == 409
    assert bob.post(URL, json=params, headers=BOB).status_code == 404
    assert not requests and alice.get(STATUS).json()["calls"] == 0
    send(alice, {**params, "expected_source_version": 1})
    assert requests[-1][-1]["transcript"] == ["新字幕", "示例"]
    assert requests[-1][-1]["section"] is True
    send(alice, note)
    assert "transcript" not in requests[-1][-1]


def test_personal_model_respects_limit_and_no_duplicate_calls(clients, requests):
    alice = clients[0]
    note = create(alice)
    model = {"version": 0, "enabled": True, "provider": "custom", "base_url": "https://model.example.com/v1",
             "model": "personal-editor", "api_key": "test-personal-key"}
    assert alice.put("/api/me/model", headers=ALICE, json=model).is_success
    with closing(connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes").fetchone()[0]
        ai_usage.ensure_tables(db)
        ai_usage.set_limit(db, owner, 1)
    headers = {**ALICE, "X-Expected-Model-Version": "1"}
    key = (owner, "edit:" + note["note_id"])
    note_chat._reserve(key)
    try:
        assert alice.post(URL, json=note, headers=headers).status_code == 409
    finally:
        note_chat._release(key)
    body = {**note, "operation": "custom", "instructions": "保留关键术语"}
    assert send(alice, body, headers)[-1]["model"] == model["model"]
    assert alice.post(URL, json=body, headers=headers).status_code == 429
    assert len(requests) == 1 and requests[0][:3] == (model["api_key"], model["model"], model["base_url"])
    assert requests[0][-1]["instructions"] == body["instructions"]


@pytest.mark.parametrize("error", ["exception", "incomplete", "conflict"])
def test_partial_or_stale_stream_has_no_success_marker(clients, monkeypatch, error):
    alice = clients[0]
    note = create(alice)

    async def broken(*args):
        yield {"type": "delta", "text": "部分内容"}
        if error == "exception":
            raise RuntimeError(KEY)
        if error == "conflict":
            with closing(connect()) as db, db:
                db.execute("UPDATE notes SET updated_at='changed' WHERE id=?", (note["note_id"],))
            yield {"type": "done", "usage": None}

    monkeypatch.setattr(bailian, "_completion", broken)
    assert [event["type"] for event in send(alice, note)] == ["delta", "error"]
    assert not note_chat._active
    assert alice.get("/api/notes").json()[0]["content"] == "未选择的保密内容"
