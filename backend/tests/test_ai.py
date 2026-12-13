"""AI API tests use real sessions, temporary databases and no external requests."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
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
    "configured": True, "model": "qwen-plus", "call_limit": None, "calls": 0, "metered_calls": 0,
    "personal": False, "provider_host": "", "asr_configured": True, "model_version": 0,
    "asr_model": "qwen-audio-3.1-asr-flash", "asr_host": "系统百炼",
    "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", KEY)
    monkeypatch.delenv("INSPIRATION_AI_MODEL", raising=False)

    def unexpected_call(**kwargs):
        pytest.fail("Unexpected provider call")

    monkeypatch.setattr(bailian, "stream", unexpected_call)


@pytest.fixture
def managed(clients):
    with closing(connect()) as db, db:
        db.execute("UPDATE auth_users SET is_admin = 1 WHERE email = 'alice@example.com'")
    return clients[:2]


def test_managed_provider_rotation_and_explicit_removal_override_environment(managed, monkeypatch):
    admin, member = managed
    settings_url = "/api/admin/settings"
    member_header = {"X-Expected-Account": "bob@example.com"}
    captured = []

    async def stream(**kwargs):
        captured.append((kwargs["api_key"], kwargs["model"]))
        yield {"type": "delta", "text": "# 生成结果"}
        yield {"type": "done", "usage": USAGE}

    monkeypatch.setattr(bailian, "stream", stream)
    for version, key in enumerate(("first-test-key", "second-test-key", "")):
        config = admin.get(settings_url, headers=ACCOUNT).json()
        del config["ai_key_set"], config["smtp_password_set"]
        model = f"selected-model-{version}"
        config.update(ai_key=key, ai_model=model)
        saved = admin.put(settings_url, headers=ACCOUNT, json=config)
        assert saved.status_code == 200
        status = member.get(STATUS)
        assert status.json()["configured"] is bool(key) and status.json()["model"] == model
        result = member.post(GENERATE, json=PAYLOAD, headers=member_header)
        if key:
            assert result.status_code == 200 and captured[-1] == (key, model)
            assert key not in result.text + status.text + saved.text
        else:
            assert result.status_code == 503
    assert len(captured) == 2
    first, second = admin.get("/api/admin/overview", headers=ACCOUNT).json()["users"]
    assert first["calls"] == 0 and second["calls"] == 2 and second["total_tokens"] == 2 * USAGE["total_tokens"]


def test_account_quota_includes_previous_usage_and_serializes_the_last_call(managed, monkeypatch):
    admin, member = managed
    user = admin.get("/api/admin/overview", headers=ACCOUNT).json()["users"][1]
    requests = []

    async def stream(**kwargs):
        requests.append(kwargs["model"])
        yield {"type": "delta", "text": "# 标题"}
        yield {"type": "done", "usage": None}

    monkeypatch.setattr(bailian, "stream", stream)

    def change(old, new):
        policy = {"is_active": True, "ai_call_limit": new, "expected": {"is_active": True, "ai_call_limit": old}}
        assert admin.patch("/api/admin/users/" + user["id"], headers=ACCOUNT, json=policy).status_code == 204
        assert member.get(STATUS).json()["call_limit"] == new

    def generate():
        return member.post(GENERATE, json=PAYLOAD, headers={"X-Expected-Account": user["email"]}).status_code

    change(None, 0)
    assert generate() == 429
    assert not requests and member.get(STATUS).json()["calls"] == 0
    change(0, 1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(generate) for _ in range(2)]
        assert sorted(result.result() for result in results) == [200, 429]
    assert len(requests) == 1
    assert member.get(STATUS).json() == {**EMPTY, "call_limit": 1, "calls": 1}
    assert admin.get(STATUS).json() == EMPTY
    change(1, 2)
    assert generate() == 200 and generate() == 429
    change(2, None)
    assert generate() == 200
    assert len(requests) == member.get(STATUS).json()["calls"] == 3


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
        assert alice.get(STATUS).json() == {**EMPTY, "configured": False, "asr_configured": False}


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


def test_model_change_blocks_legacy_or_stale_submissions_before_charge(clients):
    alice, bob, _ = clients
    seen = alice.get(STATUS, headers=ACCOUNT).json()["model_version"]
    assert seen == 0
    personal = {
        "version": seen, "enabled": True, "provider": "custom", "base_url": "https://model.example.com/v1",
        "model": "model", "api_key": "test-personal-key",
    }
    assert alice.put("/api/me/model", headers=ACCOUNT, json=personal).status_code == 200
    for headers in (ACCOUNT, {**ACCOUNT, "X-Expected-Model-Version": str(seen)}):
        result = alice.post(GENERATE, headers=headers, json=PAYLOAD)
        assert result.status_code == 409 and result.json() == {"detail": "Model changed"}
    assert alice.get(STATUS).json()["calls"] == 0
    assert bob.get(STATUS).json() == EMPTY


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
        assert calls[-1] == {
            "api_key": KEY, "model": "custom-model", "base_url": None, "template": "", "instructions": "", **payload,
        }
    assert bob.get(STATUS).json() == {**EMPTY, "model": "custom-model"}
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    assert alice.get(STATUS).json() == {
        "configured": False, "model": "custom-model", "call_limit": None, "calls": 3, "metered_calls": 2,
        "personal": False, "provider_host": "", "asr_configured": False, "model_version": 0,
        "asr_model": "qwen-audio-3.1-asr-flash", "asr_host": "系统百炼",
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
