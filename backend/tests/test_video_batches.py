"""Run batch endpoints against isolated SQLite and simulated Bilibili and text responses."""

import asyncio
from contextlib import closing
from threading import Event
from time import monotonic, sleep
from unittest.mock import AsyncMock, Mock

import pytest

from app import ai_usage, bailian, bilibili, speech, video_batches, video_jobs, video_preview
from app.database import connect

API = "/api/video-batches"
ALICE = {"X-Expected-Account": "alice@example.com", "X-Expected-Model-Version": "0"}
BOB = {"X-Expected-Account": "bob@example.com", "X-Expected-Model-Version": "0"}
URL = "https://www.bilibili.com/video/BV1xx411c7mD/"
OPTIONS = {"url": URL, "note_type": "课程笔记", "template_id": "course",
           "template": "课程内容", "model_mode": "system", "prompt_version": 2}
PARTS = (bilibili.Part(1, "第一讲", 40, URL), bilibili.Part(2, "第二讲", 50, URL + "?p=2"))
ITEMS = [{"url": p.url, "title": p.title, "existing": False, "free": False} for p in PARTS]
PLAN = {"items": ITEMS, "options": OPTIONS}


async def draft(**kwargs):
    yield {"type": "delta", "text": "# 课程\n\n重点内容。"}
    yield {"type": "done", "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def resolve(link):
        return bilibili.Video("视频标题", link, 40, transcript="[00:00:00] 重点内容")

    monkeypatch.setenv("DASHSCOPE_API_KEY", "fake-for-tests")
    monkeypatch.setattr(video_preview, "_recent", {})
    monkeypatch.setattr(bilibili, "metadata", AsyncMock(return_value=(bilibili.Metadata("公开课", "老师", "", PARTS), 1)))
    monkeypatch.setattr(bilibili, "resolve", AsyncMock(side_effect=resolve))
    monkeypatch.setattr(bailian, "stream", Mock(side_effect=draft))


def latest(client, headers=ALICE):
    response = client.get(API, headers=headers)
    assert response.is_success, response.text
    return response.json()


def wait_for(client, states, headers=ALICE):
    deadline = monotonic() + 6
    while monotonic() < deadline:
        batch = latest(client, headers)
        if [i["status"] for i in batch["items"]] == states and batch["id"] not in video_batches._drivers:
            return batch
        sleep(0.03)
    pytest.fail(str(latest(client, headers)))


def start(alice, payload=PLAN):
    response = alice.post(API, json=payload, headers=ALICE)
    assert response.status_code == 202, response.text
    return API + "/" + response.json()["id"]


def test_v3_batch_preview_and_queue_use_the_same_frozen_preferences(clients):
    alice, bob, _ = clients
    options = {**OPTIONS, "prompt_version": 3, "writing": {"tables": "avoid", "layout": "compact"}}
    assert bob.post(API, headers=BOB, json={**PLAN, "options": options}).status_code == 202
    wait_for(bob, ["completed", "completed"], BOB)
    assert all("尽量不用表格" in call.kwargs["instructions"] for call in bailian.stream.call_args_list)
    assert alice.post("/api/tasks/preview", headers=ALICE, json=options).json()["cache"] == "full"
    assert all(p["free"] for p in alice.post(API + "/preview", headers=ALICE, json=options).json())
    changed = {**options, "writing": {"tables": "prefer", "layout": "compact"}}
    assert alice.post("/api/tasks/preview", headers=ALICE, json=changed).json()["cache"] == "source"
    assert all(p["source_cached"] and not p["free"] for p in alice.post(API + "/preview", headers=ALICE, json=changed).json())
    free = {**PLAN, "items": [{**item, "free": True} for item in ITEMS]}
    assert alice.post(API, headers=ALICE, json={**free, "options": changed}).status_code == 409
    start(alice, {**free, "options": options})
    wait_for(alice, ["completed", "completed"])
    assert alice.get("/api/ai/status").json()["calls"] == 0
    assert bailian.stream.call_count == 2


def test_batch_part_preview_cache_account_and_folder(clients):
    alice, bob, guest = clients
    assert guest.get(API, headers=BOB).status_code == 401
    assert alice.get(API, headers=BOB).status_code == 409
    assert latest(alice) is None
    viewed = alice.post(API + "/preview", headers=ALICE, json=OPTIONS).json()
    assert [p["selected"] for p in viewed] == [True, False]
    assert not any(p["existing"] or p["free"] for p in viewed)
    folder = alice.post("/api/organization/folders", headers=ALICE, json={"name": "课程"}).json()["id"]
    path = start(alice, {**PLAN, "folder_id": folder})
    done = wait_for(alice, ["completed", "completed"])
    assert [item["url"] for item in done["items"]] == [p.url for p in PARTS]
    assert bob.post(path + "/cancel", headers=BOB).status_code == 404
    assert bob.get(API, headers=BOB).json() is None
    assert alice.get("/api/ai/status").json()["calls"] == 2
    library = alice.get("/api/organization", headers=ALICE).json()["items"]
    assert len(library) == 2 and all(row["folder_id"] == folder for row in library)
    assert all(p["existing"] and p["free"] for p in alice.post(API + "/preview", headers=ALICE, json=OPTIONS).json())
    assert alice.post(API, headers=ALICE, json=PLAN).status_code == 409
    assert bob.post(API, headers=BOB, json={**PLAN, "folder_id": folder}).status_code == 409
    theirs = bob.post(API + "/preview", headers=BOB, json=OPTIONS).json()
    assert all(p["free"] and not p["existing"] for p in theirs)
    assert bob.post(API, headers=BOB, json={**PLAN, "items": [{**i, "free": True} for i in ITEMS]}).is_success
    for _ in range(100):
        if len(bob.get("/api/notes").json()) == 2:
            break
        sleep(.03)
    assert len(bob.get("/api/notes").json()) == 2
    assert bob.get("/api/ai/status").json()["calls"] == 0
    assert bailian.stream.call_count == bilibili.resolve.await_count == 2
    for note in alice.get("/api/notes").json():
        assert alice.delete("/api/notes/" + note["id"], headers=ALICE,
                            params={"expected_updated_at": note["updated_at"]}).is_success
    assert latest(alice) is None


def test_invalid_duplicate_stale_or_unaffordable_batch_is_atomic(clients):
    alice = clients[0]
    for item in ({**ITEMS[0], "url": "https://localhost/secret"}, {**ITEMS[0], "url": URL + "?p=1"}):
        response = alice.post(API, json={**PLAN, "items": [ITEMS[0], item]}, headers=ALICE)
        assert response.status_code == 422 and "secret" not in response.text
    assert alice.post(API, json={**PLAN, "items": [{**ITEMS[0], "free": True}]}, headers=ALICE).status_code == 409
    assert alice.post(API, json=PLAN, headers={**ALICE, "X-Expected-Model-Version": "4"}).status_code == 409
    with closing(connect()) as db, db:
        owner = db.execute("SELECT id FROM auth_users WHERE email=?", (ALICE["X-Expected-Account"],)).fetchone()[0]
        ai_usage.ensure_tables(db)
        ai_usage.set_limit(db, owner, 1)
    assert alice.post(API, json=PLAN, headers=ALICE).status_code == 429
    assert not latest(alice)
    assert not alice.get("/api/tasks").json()
    assert bilibili.resolve.await_count == 0


@pytest.mark.parametrize("action", ["resume", "cancel"])
def test_pause_then_resume_or_cancel_persists_queued_jobs(clients, action):
    alice = clients[0]
    entered, release = Event(), Event()

    async def hold(**kwargs):
        entered.set()
        while not release.is_set():
            await asyncio.sleep(.02)
        async for event in draft():
            yield event

    bailian.stream.side_effect = hold
    path = start(alice)
    try:
        assert entered.wait(5)
        [task] = alice.get("/api/tasks").json()
        assert task["batch"]
        assert alice.post("/api/tasks/" + task["id"] + "/pause", headers=ALICE).status_code == 409
        assert alice.post(path + "/pause", headers=ALICE).json()["paused"]
        assert len(alice.get("/api/tasks").json()) == 1
        assert alice.post(API, json=PLAN, headers=ALICE).status_code == 409
        assert bilibili.resolve.await_count == 1
    finally:
        release.set()
    wait_for(alice, ["completed", "queued"])
    video_jobs._recover()
    assert latest(alice)["paused"]
    assert alice.post("/api/tasks/generate", json=OPTIONS, headers=ALICE).status_code == 409
    assert alice.post(path + "/" + action, headers=ALICE).is_success
    wait_for(alice, ["completed", "completed" if action == "resume" else "cancelled"])
    assert alice.get("/api/ai/status").json()["calls"] == (2 if action == "resume" else 1)


@pytest.mark.parametrize("shutdown", [True, False])
def test_interrupted_worker_can_be_retried_but_user_cancel_is_final_for_batch(clients, shutdown):
    alice = clients[0]
    entered = Event()

    async def hold(**kwargs):
        entered.set()
        await asyncio.Event().wait()
        yield

    bailian.stream.side_effect = hold
    path = start(alice)
    assert entered.wait(5)
    if not shutdown:
        assert alice.post(path + "/cancel", headers=ALICE).is_success
        wait_for(alice, ["cancelled", "cancelled"])
        assert alice.post(path + "/retry", headers=ALICE).status_code == 409
        return

    alice.portal.call(video_batches.stop_workers)
    video_jobs._recover()
    assert wait_for(alice, ["failed", "queued"])["paused"]
    assert bailian.stream.call_count == 1
    bailian.stream.side_effect = draft
    assert alice.post(path + "/resume", headers=ALICE).is_success
    wait_for(alice, ["failed", "completed"])
    assert alice.post(path + "/retry", headers=ALICE).is_success
    wait_for(alice, ["completed", "completed"])
    assert alice.get("/api/ai/status").json()["calls"] == 2


def test_failed_only_retry_never_double_charges(clients):
    alice = clients[0]

    async def fail(**kwargs):
        raise bailian.GenerationError("调用失败")
        yield

    bailian.stream.side_effect = [fail(), draft()]
    path = start(alice)
    first = wait_for(alice, ["failed", "completed"])
    assert alice.get("/api/ai/status").json()["calls"] == 2
    bailian.stream.side_effect = draft
    assert alice.post(path + "/retry", headers=ALICE).is_success
    second = wait_for(alice, ["completed", "completed"])
    assert second["items"][1]["note_id"] == first["items"][1]["note_id"]
    assert alice.get("/api/ai/status").json()["calls"] == 2
    assert bailian.stream.call_count == 3


def test_cached_queue_item_expiring_while_paused_never_falls_back_to_paid_generation(clients):
    alice, bob, _ = clients
    assert bob.post(API, headers=BOB, json={**PLAN, "items": [ITEMS[1]]}).is_success
    for _ in range(150):
        if bob.get("/api/notes").json():
            break
        sleep(.02)
    entered, release = Event(), Event()

    async def hold(**kwargs):
        entered.set()
        while not release.is_set():
            await asyncio.sleep(.01)
        async for event in draft():
            yield event

    bailian.stream.side_effect = hold
    path = start(alice, {**PLAN, "items": [ITEMS[0], {**ITEMS[1], "free": True}]})
    try:
        assert entered.wait(5)
        assert alice.post(path + "/pause", headers=ALICE).is_success
    finally:
        release.set()
    wait_for(alice, ["completed", "queued"])
    with closing(connect()) as db, db:
        db.execute("DELETE FROM system_video_results WHERE url=?", (PARTS[1].url,))
    assert alice.post(path + "/resume", headers=ALICE).is_success
    result = wait_for(alice, ["completed", "failed"])
    assert "未扣除额度" in result["items"][1]["message"]
    assert alice.get("/api/ai/status").json()["calls"] == 1
    assert bailian.stream.call_count == 2


def test_retry_first_asr_block_at_quota_limit_uses_existing_charge(clients, monkeypatch):
    alice = clients[0]
    with closing(connect()) as db, db:
        owner = db.execute("SELECT id FROM auth_users WHERE email=?", (ALICE["X-Expected-Account"],)).fetchone()[0]
        ai_usage.ensure_tables(db)
        ai_usage.set_limit(db, owner, 1)
    attempts = []

    async def transcribe(url, *, on_progress, **kwargs):
        await on_progress(1, 1)
        attempts.append(url)
        if len(attempts) == 1:
            raise speech.SpeechError("模拟网络故障")
        return "[00:00:00] 内容"

    monkeypatch.setattr(speech, "transcribe", transcribe)
    bilibili.resolve.side_effect = None
    bilibili.resolve.return_value = bilibili.Video("音频", URL, 40, audio_url="https://cdn.bilivideo.com/a")
    path = start(alice, {**PLAN, "items": [ITEMS[0]]})
    wait_for(alice, ["failed"])
    assert alice.get("/api/ai/status").json()["calls"] == 1
    assert alice.post(path + "/retry", headers=ALICE).is_success
    wait_for(alice, ["completed"])
    assert len(attempts) == 2
    assert alice.get("/api/ai/status").json()["calls"] == 1
