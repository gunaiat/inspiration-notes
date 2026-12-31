"""Exercise both generation routes against private notes without contacting a provider."""

import json
from contextlib import closing

import pytest

from app import ai_usage, bailian, study_generation
from app.database import connect

ALICE = {"X-Expected-Account": "alice@example.com", "X-Expected-Model-Version": "0"}
BOB = {**ALICE, "X-Expected-Account": "bob@example.com"}
CARDS = "/api/flashcards/generate"
SOURCES = "/api/study/sources"


def save(client, title, text):
    return client.post("/api/notes", headers=ALICE, json={"title": title, "content": text}).json()


@pytest.fixture
def calls(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "offline")
    items = []

    async def respond(key, model, base_url, prompt, payload, limit):
        items.append(payload)
        row = {"source": len(payload["notes"]), "front": "问题", "back": "答案"}
        yield {"type": "delta", "text": "```json\n" + json.dumps([row]) + "\n```"}
        yield {"type": "done", "usage": {"prompt_tokens": 27, "completion_tokens": 4, "total_tokens": 31}}

    monkeypatch.setattr(bailian, "_completion", respond)
    return items


def test_picker_is_private_and_generation_orders_and_bounds_context(clients, calls):
    alice, bob, guest = clients
    a = save(alice, "短", "视频来源：<https://example.com>\n\n第一节")
    b = save(alice, "长", "课程" * 45000 + "第二节结束")
    response = alice.get(SOURCES, headers=ALICE)
    assert response.headers["cache-control"] == "no-store"
    assert [set(item) for item in response.json()] == [{"id", "title", "updated_at"}] * 2
    assert bob.get(SOURCES, headers=BOB).json() == []
    assert bob.get(SOURCES, headers=ALICE).status_code == 409
    assert guest.get(SOURCES, headers=ALICE).status_code == 401
    request = {"note_ids": [b["id"], a["id"]], "count": 1,
               "expected_revisions": [b["updated_at"], a["updated_at"]]}
    result = alice.post(CARDS, headers=ALICE, json=request)
    assert result.status_code == 201, result.text
    assert result.json()[0]["note_id"] == a["id"]
    first, second = calls[0]["notes"]
    assert first["text"].endswith("第二节结束") and len(first["text"]) + len(second["text"]) <= 32000
    assert second == {"title": "短", "source": 2, "text": "第一节"}
    assert a["id"] not in str(calls)
    usage = alice.get("/api/ai/status", headers=ALICE).json()
    assert usage["calls"] == usage["metered_calls"] == 1 and usage["total_tokens"] == 31


def test_invalid_stale_and_unowned_study_inputs_cost_nothing(clients, calls):
    alice, bob, _ = clients
    note = save(alice, "示例", "正文")
    empty = save(alice, "空", "  ")
    request = {"note_ids": [note["id"]], "count": 1}
    assert bob.post(CARDS, headers=BOB, json=request).status_code == 404
    for changes in ({"count": True}, {"note_ids": []}, {"note_ids": request["note_ids"] * 2},
                    {"course_id": "c"}, {"note_ids": [empty["id"]]}, {"expected_revisions": []}):
        assert alice.post(CARDS, headers=ALICE, json={**request, **changes}).status_code == 422
    assert alice.post(CARDS, headers=ALICE, json={**request, "expected_revisions": ["old"]}).status_code == 409
    assert alice.post(CARDS, headers={**ALICE, "X-Expected-Model-Version": "1"}, json=request).status_code == 409
    with closing(connect()) as db, db:
        ai_usage.ensure_tables(db)
        owner = db.execute("SELECT id FROM auth_users WHERE email=?", (ALICE["X-Expected-Account"],)).fetchone()[0]
        ai_usage.set_limit(db, owner, 0)
    assert alice.post(CARDS, headers=ALICE, json=request).status_code == 429
    assert not calls and alice.get("/api/ai/status").json()["calls"] == 0


def test_whole_course_uses_owned_lessons_and_checks_the_approved_version(clients, calls):
    alice, bob, _ = clients
    ids = [save(alice, title, "正文")["id"] for title in ["入门", "实践"]]
    course = alice.post("/api/courses", headers=ALICE, json={"title": "课程", "note_ids": ids}).json()
    request = {"course_id": course["id"], "expected_sources": course["sources_version"], "count": 1}
    assert bob.post(CARDS, json=request, headers=BOB).status_code == 404
    response = alice.post(CARDS, headers=ALICE, json=request)
    assert response.status_code == 201 and response.json()[0]["note_id"] == ids[1]
    assert [entry["title"] for entry in calls[0]["notes"]] == ["入门", "实践"]
    note = alice.get("/api/notes/" + ids[1], headers=ALICE).json()
    update = {"title": "实践", "content": "已修改", "expected_updated_at": note["updated_at"]}
    assert alice.put("/api/notes/" + ids[1], headers=ALICE, json=update).is_success
    assert alice.post(CARDS, headers=ALICE, json=request).status_code == 409
    assert len(calls) == 1


def test_note_change_during_model_call_discards_stale_results(clients, calls, monkeypatch):
    alice = clients[0]
    note = save(alice, "入门", "旧内容")
    original = bailian._completion

    async def changed(*args):
        with closing(connect()) as db, db:
            db.execute("UPDATE notes SET content='修改',updated_at='new' WHERE id=?", (note["id"],))
        async for event in original(*args):
            yield event

    monkeypatch.setattr(bailian, "_completion", changed)
    request = {"note_ids": [note["id"]], "count": 1}
    assert alice.post(CARDS, headers=ALICE, json=request).status_code == 409
    assert not alice.get("/api/flashcards", headers=ALICE).json()["cards"]
    assert len(calls) == 1


@pytest.mark.parametrize("reply", ["missing", "[]", "{}", "[true]", '[{"source":true}]',
                                   '[{"source":0}]', '[{"source":2}]', '[{"source":1, "raw":NaN}]'])
def test_bad_model_output_never_maps_to_a_note(reply):
    with pytest.raises(study_generation.HTTPException) as caught:
        study_generation._decode(reply, 1, ["id"])
    assert caught.value.status_code == 502
