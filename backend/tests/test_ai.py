"""AI API tests use real sessions, temporary databases and no external requests."""

import asyncio
from contextlib import closing
import json

import pytest

from app import ai, bailian
from app.database import connect

STATUS = "/api/ai/status"
GENERATE = "/api/ai/generate"
ACCOUNT = {"X-Expected-Account": "alice@example.com"}
KEY = "private-test-api-key"
PAYLOAD = {"text": "原始字幕内容", "template": "私人模板", "instructions": "私人指令"}
USAGE = {"prompt_tokens": 50, "completion_tokens": 17, "total_tokens": 67}
EMPTY = {
    "configured": True, "model": "qwen-plus", "calls": 0, "metered_calls": 0,
    "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", KEY)
    monkeypatch.delenv("INSPIRATION_AI_MODEL", raising=False)

    def unexpected_call(**kwargs):
        pytest.fail("Unexpected provider call")

    monkeypatch.setattr(bailian, "stream", unexpected_call)


def test_access_and_missing_configuration(clients, monkeypatch):
    alice, bob, guest = clients
    for client, headers, expected in (
        (guest, ACCOUNT, 401),
        (bob, ACCOUNT, 409),
        (alice, {**ACCOUNT, "Origin": "https://attacker.example"}, 403),
    ):
        assert client.get(STATUS, headers=headers).status_code == expected
        assert client.post(GENERATE, headers=headers, json=PAYLOAD).status_code == expected
    assert alice.post(GENERATE, json=PAYLOAD).status_code == 422
    assert alice.get(STATUS).json() == EMPTY
    for key in ("", " \t "):
        monkeypatch.setenv("DASHSCOPE_API_KEY", key)
        assert alice.post(GENERATE, headers=ACCOUNT, json=PAYLOAD).status_code == 503
        assert alice.get(STATUS).json() == {**EMPTY, "configured": False}


def test_validation_rejects_overflow_without_returning_source(clients):
    alice, _, _ = clients
    for invalid in (
        {"text": ""}, {"text": "  \n "}, {"text": 42}, {"template": None},
        {"instructions": []}, {"api_key": KEY}, {"model": "custom"},
        {"text": PAYLOAD["text"] * 12_001}, {"template": PAYLOAD["template"] * 5_001},
        {"instructions": PAYLOAD["instructions"] * 501},
    ):
        response = alice.post(GENERATE, headers=ACCOUNT, json={**PAYLOAD, **invalid})
        assert response.status_code == 422
        assert all(value not in response.text for value in [KEY, *PAYLOAD.values()])
    assert alice.get(STATUS).json() == EMPTY


def test_stream_and_account_aggregates_without_content_storage(clients, monkeypatch):
    alice, bob, _ = clients
    monkeypatch.setenv("INSPIRATION_AI_MODEL", " custom-model ")
    calls = []

    async def stream(**kwargs):
        calls.append(kwargs)
        yield {"type": "delta", "text": "# 笔记\n\n"}
        yield {"type": "delta", "text": "生成的私密结果"}
        yield {"type": "done", "usage": None if len(calls) == 2 else USAGE}

    monkeypatch.setattr(bailian, "stream", stream)
    boundary = {"text": "😀" * 60_000, "template": "中" * 20_000, "instructions": "文" * 2_000}
    for payload in (PAYLOAD, {"text": " 问题\n"}, boundary):
        response = alice.post(GENERATE, headers=ACCOUNT, json=payload)
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/x-ndjson"
        assert response.headers["cache-control"] == "no-store"
        assert response.content.endswith(b"\n")
        assert list(map(json.loads, response.iter_lines())) == [
            {"type": "delta", "text": "# 笔记\n\n"},
            {"type": "delta", "text": "生成的私密结果"},
            {"type": "done", "model": "custom-model", "usage": None if len(calls) == 2 else USAGE},
        ]
        assert calls[-1] == {"api_key": KEY, "model": "custom-model", "template": "", "instructions": "", **payload}
    assert bob.get(STATUS).json() == {**EMPTY, "model": "custom-model"}
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    assert alice.get(STATUS).json() == {
        "configured": False, "model": "custom-model", "calls": 3, "metered_calls": 2,
        "prompt_tokens": 100, "completion_tokens": 34, "total_tokens": 134,
    }
    assert alice.get("/api/notes").json() == []
    with closing(connect()) as db:
        contents = "\n".join(db.iterdump())
    assert all(value not in contents for value in [KEY, *PAYLOAD.values(), "生成的私密结果"])


@pytest.mark.parametrize("failure", ["known", "unexpected", "truncated", "empty"])
def test_failed_or_incomplete_stream_never_reports_success(clients, monkeypatch, failure):
    alice, _, _ = clients

    async def stream(**kwargs):
        if failure == "empty":
            yield {"type": "done", "usage": None}
            return
        yield {"type": "delta", "text": "片段"}
        if failure == "known":
            raise bailian.GenerationError("百炼请求超时，请稍后重试。")
        if failure == "unexpected":
            raise RuntimeError(KEY + kwargs["text"])

    monkeypatch.setattr(bailian, "stream", stream)
    response = alice.post(GENERATE, headers=ACCOUNT, json=PAYLOAD)
    events = list(map(json.loads, response.iter_lines()))
    assert [event["type"] for event in events] == (["error"] if failure == "empty" else ["delta", "error"])
    if failure == "known":
        assert events[-1]["message"] == "百炼请求超时，请稍后重试。"
    assert KEY not in response.text and PAYLOAD["text"] not in response.text
    assert alice.get(STATUS).json() == {**EMPTY, "calls": 1}


def test_cancel_during_send_closes_upstream_before_reading_more(clients, monkeypatch):
    alice, _, _ = clients
    with closing(connect()) as db:
        owner_id = db.execute("SELECT id FROM auth_users WHERE email = ?", (ACCOUNT["X-Expected-Account"],)).fetchone()[0]
    closed = False

    async def stream(**kwargs):
        nonlocal closed
        try:
            yield {"type": "delta", "text": "第一块"}
            pytest.fail("Provider should not be read ahead")
        finally:
            closed = True

    async def send(message):
        if message["type"] == "http.response.body":
            assert json.loads(message["body"]) == {"type": "delta", "text": "第一块"}
            raise asyncio.CancelledError

    async def cancel():
        response = ai.generate(ai.GenerationInput(**PAYLOAD), ACCOUNT["X-Expected-Account"], owner_id)
        with pytest.raises(asyncio.CancelledError):
            await response.stream_response(send)
        assert closed

    monkeypatch.setattr(bailian, "stream", stream)
    asyncio.run(cancel())
    assert alice.get(STATUS).json() == {**EMPTY, "calls": 1}
