"""Study cards in isolated accounts, with real FSRS and an offline model."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json

from fsrs import Card, Rating, Scheduler
import pytest

from app import bailian, flashcards
from app.database import connect

API = "/api/flashcards"
ALICE = {"X-Expected-Account": "alice@example.com", "X-Expected-Model-Version": "0"}
BOB = {**ALICE, "X-Expected-Account": "bob@example.com"}
FACES = {"front": "提交暂存区的修改用哪条命令？", "back": "git commit"}


def note(client):
    return client.post("/api/notes", headers=ALICE, json={"title": "版本控制", "content": "用 git commit 提交。"}).json()


def card(client, **options):
    result = client.post(API, headers=ALICE, json={**FACES, **options})
    assert result.status_code == 201, result.text
    assert result.headers["cache-control"] == "no-store"
    assert "schedule" not in result.text and "owner_id" not in result.text
    return result.json()


def board(client, **options):
    return client.post(API + "/search", headers=ALICE, json=options).json()


def rate(client, item, rating, headers=ALICE):
    return client.post(f"{API}/{item['id']}/review", headers=headers,
                       json={"revision": item["revision"], "rating": rating})


def test_private_card_visibility_and_cascades(clients):
    alice, bob, guest = clients
    source = note(alice)
    assert guest.get(API, headers=ALICE).status_code == 401
    assert alice.get(API, headers=BOB).status_code == 409
    assert alice.get(API).status_code == 422
    assert alice.get(API, headers={**ALICE, "Origin": "https://other.example.org"}).status_code == 403
    assert bob.post(API, headers=BOB, json={**FACES, "note_id": source["id"]}).status_code == 404
    saved = card(alice, note_id=source["id"])
    assert saved["note_title"] == source["title"] and saved["stage"] == "new"
    assert bob.get(API, headers=BOB).json()["cards"] == []
    assert bob.get(API + "/next", headers=BOB).json() is None
    assert rate(bob, saved, 1, BOB).status_code == 404
    path = API + "/" + saved["id"]
    assert bob.put(path, headers=BOB, json={**FACES, "revision": 0}).status_code == 404
    assert bob.delete(path, headers=BOB, params={"revision": 0}).status_code == 404
    assert rate(alice, saved, 4).status_code == 200
    unlinked = card(alice)
    assert board(alice, query="版本控制")["matched"] == 1
    assert board(alice, query="GIT")["matched"] == 2
    assert board(alice, stage="due")["cards"] == [unlinked]
    assert board(alice)["stats"]["week"][-1]["reviews"] == 1
    assert alice.delete("/api/notes/" + source["id"], headers=ALICE,
                        params={"expected_updated_at": source["updated_at"]}).status_code == 204
    after = board(alice)
    assert after["cards"] == [unlinked] and after["stats"]["total"] == 1
    with closing(connect()) as db:
        assert db.execute("SELECT count(*) FROM flashcard_reviews").fetchone()[0] == 0


@pytest.mark.parametrize("rating", [1, 2, 3, 4])
def test_four_fsrs_plans_persist_and_prevent_double_rating(clients, monkeypatch, rating):
    alice = clients[0]
    now = datetime(2026, 4, 1, 4, tzinfo=timezone.utc)
    monkeypatch.setattr(flashcards, "_now", lambda: now)
    saved = card(alice)
    preview = alice.get(API + "/next", headers=ALICE).json()
    assert preview["card"] == saved
    scheduler = Scheduler(enable_fuzzing=False)
    expected, _ = scheduler.review_card(Card(due=now), Rating(rating), now)
    assert preview["intervals"][rating - 1] == (expected.due - now).total_seconds()
    reviewed = rate(alice, saved, rating).json()
    assert datetime.fromisoformat(reviewed["due"]) == expected.due
    assert reviewed["reviews"] == reviewed["revision"] == 1
    assert rate(alice, saved, rating).status_code == 409
    assert rate(alice, reviewed, rating).status_code == 409
    assert alice.get(API + "/next", headers=ALICE).json() is None
    stats = board(alice)["stats"]
    assert stats["ready"] == 0 and stats["week"][-1]["reviews"] == 1
    assert stats["due_today"] == int(expected.due.astimezone().date() == now.astimezone().date())
    now = expected.due
    assert alice.get(API + "/next", headers=ALICE).json()["card"] == reviewed
    expected, _ = scheduler.review_card(expected, Rating.Easy, now)
    again = rate(alice, reviewed, 4).json()
    assert datetime.fromisoformat(again["due"]) == expected.due and again["reviews"] == 2
    if rating == 4:
        assert again["stage"] == "mastered" and board(alice)["stats"]["mastered"] == 1
    now += timedelta(days=7)
    assert not sum(day["reviews"] for day in board(alice)["stats"]["week"])
    assert alice.get("/api/ai/status").json()["calls"] == 0


def test_edit_delete_and_input_validation(clients):
    alice = clients[0]
    for options in ({"front": "  "}, {"front": "x" * 501}, {"back": "a" * 2401}, {"schedule": "private"},
                    {"model": "private"}, {"front": "x\x00private"}):
        result = alice.post(API, headers=ALICE, json={**FACES, **options})
        assert result.status_code == 422 and "private" not in result.text
    initial = card(alice)
    for invalid in (0, -1, True, "3", 5):
        assert rate(alice, initial, invalid).status_code == 422
    reviewed = rate(alice, initial, 4).json()
    path = API + "/" + initial["id"]
    assert alice.put(path, headers=ALICE, json={**FACES, "revision": 0}).status_code == 409
    edited = alice.put(path, headers=ALICE, json={**FACES, "front": "  新问题 ", "revision": 1}).json()
    assert edited == {**reviewed, "front": "新问题", "revision": 2}
    assert alice.delete(path, headers=ALICE, params={"revision": 1}).status_code == 409
    assert alice.delete(path, headers=ALICE, params={"revision": 2}).status_code == 204
    assert board(alice)["stats"]["total"] == 0


def test_generated_cards_are_atomic_and_traceable(clients, monkeypatch):
    alice, bob, _ = clients
    source = note(alice)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "offline-test")
    monkeypatch.setenv("INSPIRATION_AI_MODEL", "card-model")
    one = {**FACES, "source": 1}
    two = {"source": 1, "front": "另一张卡片", "back": "答案"}
    reply = [one, two]

    async def completion(*args):
        assert "记忆卡片" in args[3]
        assert args[4]["notes"][0]["title"] == source["title"]
        yield {"type": "delta", "text": json.dumps(reply)}
        yield {"type": "done", "usage": {"prompt_tokens": 7, "completion_tokens": 9, "total_tokens": 16}}

    monkeypatch.setattr(bailian, "_completion", completion)
    path = API + "/generate"
    request = {"count": 2, "note_ids": [source["id"]]}
    assert bob.post(path, headers=BOB, json=request).status_code == 404
    assert alice.post(path, headers=ALICE, json={**request, "count": 21}).status_code == 422
    for invalid in (one, {**two, "back": ""}, {**two, "note_id": "secret"}, {**two, "source": 2}):
        reply = [one, invalid]
        result = alice.post(path, headers=ALICE, json=request)
        assert result.status_code == 502 and "secret" not in result.text
        assert not board(alice)["cards"]
    reply = [one, two]
    result = alice.post(path, headers=ALICE, json=request)
    assert result.status_code == 201, result.text
    saved = result.json()
    assert len(saved) == 2
    assert all(item["model"] == "card-model" and item["note_id"] == source["id"] for item in saved)
    assert board(alice)["stats"]["ready"] == 2
    assert alice.get("/api/ai/status").json()["calls"] == 5
