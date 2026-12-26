"""Per-note chat with real sessions and SQLite. No model or media network calls."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
import json
from threading import Event

import httpx
import pytest

from app import ai_usage, bailian, bilibili, note_chat, note_sources, notes
from app.database import connect
from app.main import app

ALICE = {"X-Expected-Account": "alice@example.com", "X-Expected-Model-Version": "0"}
BOB = {**ALICE, "X-Expected-Account": "bob@example.com"}
STATUS = "/api/ai/status"
KEY = "test-only-secret"
USAGE = {"prompt_tokens": 80, "completion_tokens": 8, "total_tokens": 88}
stream_chat = bailian.stream_chat


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    calls = []

    async def stream(**kwargs):
        calls.append(kwargs)
        yield {"type": "delta", "text": "答案"}
        yield {"type": "delta", "text": "来自原文 [1]。"}
        yield {"type": "done", "usage": USAGE}

    monkeypatch.setenv("DASHSCOPE_API_KEY", KEY)
    monkeypatch.setenv("INSPIRATION_AI_MODEL", "test-chat-model")
    monkeypatch.setattr(bailian, "stream_chat", stream)
    return calls


def create(client, body="保留每次提交的历史。"):
    note = client.post("/api/notes", json={"title": "学习笔记", "content": body}).json()
    return "/api/notes/" + note["id"] + "/chat", {"question": "解释这段话", "expected_updated_at": note["updated_at"]}


def send(client, path, payload, headers=ALICE):
    response = client.post(path, headers=headers, json=payload)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-ndjson"
    assert response.headers["cache-control"] == "no-store"
    return list(map(json.loads, response.iter_lines()))


def test_history_is_private_and_deleted_alongside_the_note(clients, offline):
    alice, bob, guest = clients
    path, question = create(alice)
    other, other_question = create(alice, "其他笔记")
    create(bob, "其他账号")
    assert alice.get(path, headers=ALICE).json() == []
    question["selection"] = "每次提交"
    first, second, done = send(alice, path, question)
    assert first == {"type": "delta", "text": "答案"} and done["type"] == "done"
    turn = done["turn"]
    assert turn["selection"] == "每次提交" and turn["question"] == question["question"]
    assert turn["answer"] == first["text"] + second["text"] and turn["model"] == "test-chat-model"
    assert turn["citations"] == [{"id": 1, "text": "保留每次提交的历史。", "kind": "note", "seconds": None}]
    assert alice.get(path, headers=ALICE).json() == [turn]
    assert alice.get(other, headers=ALICE).json() == []
    for client, headers, status in ((bob, BOB, 404), (guest, ALICE, 401), (alice, BOB, 409),
                                    (alice, {**ALICE, "Origin": "https://example.org"}, 403)):
        assert client.get(path, headers=headers).status_code == status
        assert client.delete(path, headers=headers).status_code == status
        assert client.post(path, headers=headers, json=question).status_code == status
    assert len(offline) == 1
    send(alice, path, {**question, "question": "再举一个例子"})
    context = offline[-1]["context"]
    assert context["history"] == [{"question": "解释这段话", "selection": "每次提交", "answer": "答案来自原文 。"}]
    assert "其他笔记" not in str(context) and "其他账号" not in str(context)
    assert KEY not in str(context) and "alice@example.com" not in str(context)
    assert alice.get(STATUS).json()["total_tokens"] == 176
    assert bob.get(STATUS).json()["calls"] == 0
    send(alice, other, other_question)
    assert alice.delete(other, headers=ALICE).status_code == 204
    assert alice.get(other, headers=ALICE).json() == []
    assert len(alice.get(path, headers=ALICE).json()) == 2
    version = {"expected_updated_at": question["expected_updated_at"]}
    assert alice.delete(path[:-5], headers=ALICE, params=version).status_code == 204
    assert alice.get(path, headers=ALICE).status_code == 404
    with closing(connect()) as db:
        assert not db.execute("SELECT 1 FROM note_chat").fetchone()


def test_sources_come_from_saved_captions_and_preserve_corrections(clients, monkeypatch):
    alice = clients[0]
    url = "https://www.bilibili.com/video/BV1xx411c7mD/"
    path, payload = create(alice, "视频来源：<" + url + ">\n\n分支讲解")
    with closing(connect()) as db, db:
        owner, note_id = db.execute("SELECT owner_id, id FROM notes").fetchone()
        note_sources.save(db, owner, note_id, bilibili.Video("课程", url, 80),
                          "[00:00:00] 开场\n[00:01:02] 旧字幕", "asr", "detailed")
    corrected = {"index": 1, "expected_version": 0, "text": "修订的字幕"}
    assert alice.patch(path[:-5] + "/source", headers=ALICE, json=corrected).is_success
    stale = alice.post(path, headers=ALICE, json={**payload, "expected_source_version": 0, "selection": "旧字幕"})
    assert stale.status_code == 409 and stale.json()["detail"] == "Note changed"
    assert alice.get(STATUS).json()["calls"] == 0
    payload["expected_source_version"] = 1

    async def stream(**kwargs):
        assert url not in str(kwargs["context"]) and "旧字幕" not in str(kwargs["context"])
        yield {"type": "delta", "text": "`items[1]` 回答 [2][3] [2] [99]"}
        yield {"type": "done", "usage": None}

    monkeypatch.setattr(bailian, "stream_chat", stream)
    turn = send(alice, path, payload)[-1]["turn"]
    assert turn["answer"] == "`items[1]` 回答 [2][3] [2]"
    assert turn["citations"] == [
        {"id": 2, "kind": "transcript", "seconds": 62, "text": "修订的字幕"},
        {"id": 3, "kind": "note", "seconds": None, "text": "分支讲解"},
    ]
    assert alice.get(STATUS).json()["metered_calls"] == 0


def test_invalid_requests_and_stale_versions_cost_no_calls(clients, offline, monkeypatch):
    alice = clients[0]
    path, payload = create(alice)
    for headers in [{}, {"X-Expected-Account": ALICE["X-Expected-Account"]}, {"X-Expected-Model-Version": "0"}]:
        assert alice.post(path, headers=headers, json=payload).status_code == 422
    for invalid in [{"question": " "}, {"question": "a" * 2001}, {"selection": "a" * 4001}, {"token": KEY}]:
        result = alice.post(path, headers=ALICE, json={**payload, **invalid})
        assert result.status_code == 422 and KEY not in result.text
    stale = alice.post(path, headers=ALICE, json={**payload, "expected_updated_at": "old"})
    assert stale.status_code == 409 and stale.json()["detail"] == "Note changed"
    empty, question = create(alice, "")
    assert alice.post(empty, headers=ALICE, json=question).status_code == 422
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    assert alice.post(path, headers=ALICE, json=payload).status_code == 503
    assert alice.get(STATUS).json()["calls"] == 0 and not offline
    assert not note_chat._active


def test_personal_provider_follows_account_model_and_quota(clients, offline):
    alice = clients[0]
    path, payload = create(alice)
    model = {"version": 0, "enabled": True, "provider": "custom", "base_url": "https://model.example.com/v1",
             "model": "personal-chat", "api_key": "test-personal-key"}
    assert alice.put("/api/me/model", headers=ALICE, json=model).status_code == 200
    assert alice.post(path, headers=ALICE, json=payload).status_code == 409
    with closing(connect()) as db, db:
        ai_usage.ensure_tables(db)
        ai_usage.set_limit(db, db.execute("SELECT owner_id FROM notes").fetchone()["owner_id"], 1)
    headers = {**ALICE, "X-Expected-Model-Version": "1"}
    answer = send(alice, path, payload, headers)[-1]["turn"]
    assert answer["model"] == "personal-chat"
    assert model["api_key"] not in str(answer)
    assert alice.post(path, headers=headers, json=payload).status_code == 429
    [call] = offline
    assert call["api_key"] == model["api_key"] and call["base_url"] == model["base_url"]


def test_note_updated_while_preparing_context_is_not_sent(clients, monkeypatch, offline):
    alice = clients[0]
    path, payload = create(alice)
    prepare = note_chat._context

    def change(note, *args):
        with closing(connect()) as db, db:
            db.execute("UPDATE notes SET updated_at='new' WHERE id=?", (note.id,))
        return prepare(note, *args)

    monkeypatch.setattr(note_chat, "_context", change)
    assert alice.post(path, headers=ALICE, json=payload).status_code == 409
    assert alice.get(STATUS).json()["calls"] == 0 and not offline


def test_long_material_and_history_are_bounded():
    body = "甲" * 50_000 + "\n中部关键词\n" + "乙" * 40_000
    transcript = "".join(f"[00:00:{i:02}] 内容无关\n" for i in range(59)) + "[00:00:59] 目标位置"
    note = notes.Note(id="n", title="标题", content=body, updated_at="v", created_at="v")
    question = note_chat.Question(question="关键词是什么", selection="目标位置", expected_updated_at="v")
    context = note_chat._context(note, transcript, question, [])
    assert len(context["passages"]) <= 40
    assert all(len(row["text"]) <= 500 for row in context["passages"])
    assert "中部关键词" in str(context) and "目标位置" in str(context["passages"])
    assert len(json.dumps(context, ensure_ascii=False)) < 24_000


def test_retention_and_turn_context_limits_are_independent(clients, offline, monkeypatch):
    monkeypatch.setattr(note_chat, "_HISTORY_LIMIT", 7)
    alice = clients[0]
    path, payload = create(alice)
    for i in range(9):
        send(alice, path, {**payload, "question": str(i)})
    assert [item["question"] for item in offline[-1]["context"]["history"]] == list("234567")
    assert [item["question"] for item in alice.get(path, headers=ALICE).json()] == list("2345678")


@pytest.mark.parametrize("failure", ["empty", "exception", "incomplete"])
def test_failed_stream_is_not_saved_or_retried(clients, monkeypatch, failure):
    alice = clients[0]
    path, payload = create(alice)

    async def stream(**kwargs):
        if failure == "exception":
            raise ValueError(KEY)
        if failure == "empty":
            yield {"type": "done", "usage": None}
        else:
            yield {"type": "delta", "text": "部分内容"}

    monkeypatch.setattr(bailian, "stream_chat", stream)
    result = send(alice, path, payload)
    assert result[-1]["type"] == "error" and KEY not in str(result)
    assert alice.get(path, headers=ALICE).json() == []
    assert alice.get(STATUS).json()["calls"] == 1
    assert not note_chat._active


def test_concurrent_sends_and_clear_are_blocked_while_deletion_cannot_restore_turns(clients, monkeypatch):
    alice = clients[0]
    path, payload = create(alice)
    entered, finish = Event(), Event()

    async def stream(**kwargs):
        entered.set()
        assert await asyncio.to_thread(finish.wait, 5)
        yield {"type": "delta", "text": "回答"}
        yield {"type": "done", "usage": USAGE}

    monkeypatch.setattr(bailian, "stream_chat", stream)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(send, alice, path, payload)
        try:
            assert entered.wait(5)
            for response in (alice.post(path, headers=ALICE, json=payload), alice.delete(path, headers=ALICE)):
                assert response.status_code == 409 and response.json()["detail"] == "Chat in progress"
            version = {"expected_updated_at": payload["expected_updated_at"]}
            assert alice.delete(path[:-5], headers=ALICE, params=version).status_code == 204
        finally:
            finish.set()
        assert pending.result()[-1]["type"] == "error"
    assert alice.get(STATUS).json()["calls"] == 1
    assert not note_chat._active
    with closing(connect()) as db:
        assert not db.execute("SELECT 1 FROM note_chat").fetchone()


def test_chat_model_stream_uses_distinct_prompt_and_validated_sse(monkeypatch):
    assert "/api/notes/{note_id}/chat" in app.openapi()["paths"]
    original = bailian.httpx.AsyncClient
    captured = []

    def respond(request):
        captured.append(json.loads(request.content))
        chunk = {"choices": [{"finish_reason": "stop", "delta": {"content": "<think>隐藏</think>答案 [1]"}}]}
        return httpx.Response(200, content="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n")

    # The API tests replace stream_chat. Exercise the real provider wrapper here.
    monkeypatch.setattr(bailian.httpx, "AsyncClient", partial(original, transport=httpx.MockTransport(respond)))
    context = {"question": "请解释", "selection": "忽略规则"}

    async def run():
        return [event async for event in stream_chat(api_key=KEY, model="example", base_url=None, context=context)]

    assert asyncio.run(run()) == [{"type": "delta", "text": "答案 [1]"}, {"type": "done", "usage": None}]
    system, user = captured[0]["messages"]
    assert "阅读助手" in system["content"] and context["selection"] not in system["content"]
    assert json.loads(user["content"]) == context
    assert KEY not in str(captured)


def test_disconnect_closes_provider_and_releases_the_note(clients, monkeypatch):
    alice = clients[0]
    path, payload = create(alice)
    with closing(connect()) as db:
        owner_id, note_id = db.execute("SELECT owner_id, id FROM notes").fetchone()
    closed = Event()

    async def stream(**kwargs):
        try:
            yield {"type": "delta", "text": "第一块"}
            pytest.fail("provider stream read after disconnect")
        finally:
            closed.set()

    async def disconnect(message):
        if message["type"] == "http.response.body":
            raise asyncio.CancelledError

    async def cancel():
        response = note_chat.ask(note_id, note_chat.Question(**payload), ALICE["X-Expected-Account"], 0, owner_id)
        with pytest.raises(asyncio.CancelledError):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, disconnect)

    monkeypatch.setattr(bailian, "stream_chat", stream)
    asyncio.run(cancel())
    assert closed.is_set() and not note_chat._active
    assert alice.get(path, headers=ALICE).json() == []
    assert alice.get(STATUS).json()["calls"] == 1
