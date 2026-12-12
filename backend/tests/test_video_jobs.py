"""Run the background video worker with real accounts and SQLite, but no external calls."""

import asyncio
from contextlib import closing
from threading import Event
from time import monotonic, sleep
from unittest.mock import AsyncMock, Mock

import pytest

from app import ai_usage, bailian, bilibili, speech, tasks, video_jobs
from app.database import connect

GENERATE = "/api/tasks/generate"
STATUS = "/api/ai/status"
ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}
KEY = "private-fake-key"
PAYLOAD = {
    "url": "https://b23.tv/demo?p=2&tracking=private-tracker",
    "note_type": "课程笔记", "template_id": "my-course",
    "template": "## 复习提纲\n{{content}}", "instructions": "列出三个复习问题",
    "allow_asr": True,
}
CANONICAL = "https://www.bilibili.com/video/BV1xx411c7mD/?p=2"
CAPTIONS = bilibili.Video("公开课程 · P2", CANONICAL, 240, transcript="[00:00:03] 私人字幕")
AUDIO = bilibili.Video("公开课程 · P2", CANONICAL, 240, audio_url="https://cdn.bilivideo.com/track?token=private")
TRANSCRIPT = "[00:00:00] 语音识别原文\n[00:03:00] 第二段"
USAGE = {"prompt_tokens": 75, "completion_tokens": 25, "total_tokens": 100}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def transcribe(url, *, api_key, on_progress):
        await on_progress(1, 2)
        await on_progress(2, 2)
        return TRANSCRIPT

    async def stream(**kwargs):
        yield {"type": "delta", "text": "# 函数入门\n\n"}
        yield {"type": "delta", "text": "## 要点\n函数的定义。"}
        yield {"type": "done", "usage": USAGE}

    monkeypatch.setenv("DASHSCOPE_API_KEY", KEY)
    monkeypatch.setenv("INSPIRATION_AI_MODEL", "test-note-model")
    monkeypatch.setattr(bilibili, "resolve", AsyncMock(return_value=CAPTIONS))
    monkeypatch.setattr(speech, "transcribe", AsyncMock(side_effect=transcribe))
    monkeypatch.setattr(bailian, "stream", Mock(side_effect=stream))


def start(client, *, model_version=None, **changes):
    headers = ALICE if model_version is None else {**ALICE, "X-Expected-Model-Version": str(model_version)}
    response = client.post(GENERATE, headers=headers, json={**PAYLOAD, **changes})
    assert response.status_code == 202
    task = response.json()
    assert task["status"] == "resolving" and task["url"] == "https://b23.tv/demo?p=2"
    return "/api/tasks/" + task["id"]


def finished(client, path):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        response = client.get(path)
        assert response.status_code == 200
        task = response.json()
        if task["status"] not in tasks.ACTIVE and task["id"] not in video_jobs._jobs:
            return task
        sleep(0.01)
    pytest.fail("Worker did not finish")


def set_limit(limit):
    with closing(connect()) as db, db:
        ai_usage.ensure_tables(db)
        owner = db.execute("SELECT id FROM auth_users WHERE email='alice@example.com'").fetchone()[0]
        ai_usage.set_limit(db, owner, limit)


def test_generation_requires_current_account_valid_input_and_configuration(clients, monkeypatch):
    alice, bob, guest = clients
    for client, headers, status in (
        (guest, ALICE, 401), (bob, ALICE, 409), (alice, {}, 422),
        (alice, {**ALICE, "Origin": "https://attacker.example"}, 403),
    ):
        assert client.post(GENERATE, headers=headers, json=PAYLOAD).status_code == status
    for invalid in (
        {"url": "https://127.0.0.1/"}, {"template": " "}, {"instructions": "x" * 2001},
        {"allow_asr": "true"}, {"api_key": KEY}, {"audio_url": AUDIO.audio_url},
    ):
        response = alice.post(GENERATE, headers=ALICE, json={**PAYLOAD, **invalid})
        assert response.status_code == 422
        assert all(value not in response.text for value in (KEY, AUDIO.audio_url, "x" * 100))
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    assert alice.post(GENERATE, headers=ALICE, json=PAYLOAD).status_code == 503
    assert alice.get("/api/tasks").json() == []
    bilibili.resolve.assert_not_awaited()


@pytest.mark.parametrize("video", [CAPTIONS, AUDIO], ids=["captions", "audio"])
def test_generates_one_private_note_and_charges_one_job(clients, video):
    alice, bob, guest = clients
    set_limit(1)
    bilibili.resolve.return_value = video
    path = start(alice)
    task = finished(alice, path)
    assert task["status"] == "completed" and task["url"] == CANONICAL and task["title"] == video.title
    assert task["note_type"] == PAYLOAD["note_type"] and task["template_id"] == PAYLOAD["template_id"]
    assert alice.get("/api/tasks").json() == [task]
    bilibili.resolve.assert_awaited_once_with("https://b23.tv/demo?p=2")
    if video.transcript:
        speech.transcribe.assert_not_awaited()
    else:
        speech.transcribe.assert_awaited_once()
        assert speech.transcribe.await_args.args == (AUDIO.audio_url,)
        assert speech.transcribe.await_args.kwargs["api_key"] == KEY
    bailian.stream.assert_called_once_with(
        api_key=KEY, model="test-note-model", base_url=None, text=video.transcript or TRANSCRIPT,
        template=PAYLOAD["template"], instructions=PAYLOAD["instructions"],
    )
    note_path = "/api/notes/" + task["note_id"]
    note = alice.get(note_path).json()
    assert note["title"] == "函数入门"
    assert note["content"] == f"视频来源：<{CANONICAL}>\n\n## 要点\n函数的定义。"
    assert alice.get("/api/notes").json() == [note]
    assert guest.get(path).status_code == 401 and bob.get(path).status_code == 404
    assert bob.get(note_path).status_code == 404 and bob.get("/api/tasks").json() == []
    assert bob.delete(path, headers=BOB).status_code == 404
    usage = alice.get(STATUS).json()
    assert usage["calls"] == usage["metered_calls"] == 1 and usage["total_tokens"] == 100
    assert bob.get(STATUS).json()["calls"] == 0
    assert alice.post(GENERATE, headers=ALICE, json=PAYLOAD).status_code == 429
    bilibili.resolve.assert_awaited_once()
    with closing(connect()) as db:
        data = "\n".join(db.iterdump())
    for secret in (
        KEY, PAYLOAD["template"], PAYLOAD["instructions"], "private-tracker",
        AUDIO.audio_url, TRANSCRIPT if video.transcript else CAPTIONS.transcript,
    ):
        assert secret not in data
    assert alice.post(path + "/cancel", headers=ALICE).json() == task
    assert alice.delete(path, headers=ALICE).status_code == 204
    assert alice.get(note_path).json() == note
    original = alice.get(note_path + "/source", headers=ALICE).json()
    assert original["transcript"] == (video.transcript or TRANSCRIPT)
    assert original["kind"] == ("captions" if video.transcript else "asr")
    assert original["transcript"] not in task["message"]


def test_deleted_note_unlinks_completed_task_and_preserves_source_for_retry(clients):
    alice, _, _ = clients
    path = start(alice)
    task = finished(alice, path)
    note_path = "/api/notes/" + task["note_id"]
    version = alice.get(note_path, headers=ALICE).json()["updated_at"]
    assert alice.delete(note_path, headers=ALICE, params={"expected_updated_at": version}).status_code == 204
    record = alice.get(path, headers=ALICE).json()
    assert record["url"] == CANONICAL and record["status"] == "completed"
    assert record["message"] == "笔记已删除" and "note_id" not in record


def test_no_captions_without_consent_stops_before_charge(clients):
    alice, _, _ = clients
    bilibili.resolve.return_value = AUDIO
    task = finished(alice, start(alice, allow_asr=False))
    assert task["status"] == "failed" and "字幕" in task["message"] and "note_id" not in task
    speech.transcribe.assert_not_awaited()
    bailian.stream.assert_not_called()
    assert alice.get(STATUS).json()["calls"] == 0 and alice.get("/api/notes").json() == []


def test_quota_rechecked_after_resolving_before_paid_request(clients):
    alice, _, _ = clients

    async def resolve(url):
        set_limit(0)
        return CAPTIONS

    bilibili.resolve.side_effect = resolve
    task = finished(alice, start(alice))
    assert task["status"] == "failed" and "上限" in task["message"]
    bailian.stream.assert_not_called()
    assert alice.get(STATUS).json()["calls"] == 0 and alice.get("/api/notes").json() == []


@pytest.mark.parametrize("stage", ["resolving", "transcribing", "generating"])
def test_cancel_active_job_stops_worker_and_never_saves_a_partial_note(clients, stage):
    alice, bob, guest = clients
    started, stopped = Event(), Event()

    async def block(*args, **kwargs):
        if stage == "transcribing":
            await kwargs["on_progress"](1, 2)
        try:
            started.set()
            await asyncio.Future()
        finally:
            stopped.set()

    async def stream(**kwargs):
        yield {"type": "delta", "text": "未完成的草稿"}
        await block()

    if stage == "resolving":
        bilibili.resolve.side_effect = block
    elif stage == "transcribing":
        bilibili.resolve.return_value = AUDIO
        speech.transcribe.side_effect = block
    else:
        bailian.stream.side_effect = stream
    path = start(alice)
    assert started.wait(5)
    assert alice.get(path).json()["status"] == stage
    assert alice.post(GENERATE, json=PAYLOAD, headers=ALICE).status_code == 409
    assert alice.delete(path, headers=ALICE).status_code == 409
    for client, headers, status in ((guest, ALICE, 401), (alice, {}, 422), (alice, BOB, 409), (bob, BOB, 404)):
        assert client.post(path + "/cancel", headers=headers).status_code == status
    assert not stopped.is_set()
    assert alice.post(path + "/cancel", headers=ALICE).json()["status"] == "cancelled"
    assert stopped.wait(5)
    task = finished(alice, path)
    assert task["status"] == "cancelled" and "note_id" not in task
    assert alice.get("/api/notes").json() == []
    assert alice.get(STATUS).json()["calls"] == (0 if stage == "resolving" else 1)
    assert alice.delete(path, headers=ALICE).status_code == 204


@pytest.mark.parametrize("failure", ["audio", "truncated", "unexpected"])
def test_worker_failure_discards_incomplete_content_and_sanitizes_errors(clients, failure):
    alice, _, _ = clients

    async def stream(**kwargs):
        yield {"type": "delta", "text": "未完成的草稿"}
        if failure == "unexpected":
            raise RuntimeError(KEY + CAPTIONS.transcript)

    if failure == "audio":
        bilibili.resolve.return_value = AUDIO
        speech.transcribe.side_effect = speech.SpeechError("无法下载音轨")
    bailian.stream.side_effect = stream
    task = finished(alice, start(alice))
    assert task["status"] == "failed" and "note_id" not in task and task["message"]
    assert alice.get("/api/notes").json() == []
    assert alice.get(STATUS).json()["calls"] == (0 if failure == "audio" else 1)
    with closing(connect()) as db:
        data = "\n".join(db.iterdump())
    assert all(value not in data for value in (KEY, CAPTIONS.transcript, AUDIO.audio_url, "未完成的草稿"))


def test_note_insert_rolls_back_if_linking_to_the_job_fails(clients):
    alice, _, _ = clients
    with closing(connect()) as db, db:
        db.execute(
            """CREATE TRIGGER refuse_completion BEFORE UPDATE OF status ON tasks
               WHEN NEW.status = 'completed' BEGIN SELECT RAISE(ABORT, 'private-db-error'); END"""
        )
    task = finished(alice, start(alice))
    assert task["status"] == "failed" and "note_id" not in task and "private-db-error" not in task["message"]
    assert alice.get("/api/notes").json() == []


def test_restart_marks_interrupted_work_failed_without_replaying_it(clients):
    alice, _, _ = clients
    bookmark = alice.post("/api/tasks", json={"url": CANONICAL}).json()
    with closing(connect()) as db, db:
        db.executemany(
            """INSERT INTO tasks (id,owner_id,url,status,created_at)
               SELECT ?,owner_id,url,?,created_at FROM tasks WHERE id=?""",
            [(stage, stage, bookmark["id"]) for stage in tasks.ACTIVE],
        )
    video_jobs._recover()
    assert alice.get("/api/tasks/" + bookmark["id"]).json() == bookmark
    for stage in tasks.ACTIVE:
        task = alice.get("/api/tasks/" + stage).json()
        assert task["status"] == "failed" and "重启" in task["message"]
    assert alice.get(STATUS).json()["calls"] == 0
    bilibili.resolve.assert_not_awaited()
    speech.transcribe.assert_not_awaited()
    bailian.stream.assert_not_called()


@pytest.mark.parametrize("has_asr", [True, False])
def test_personal_video_model_never_shares_credentials_with_asr(clients, monkeypatch, has_asr):
    alice, bob, _ = clients
    if not has_asr:
        monkeypatch.delenv("DASHSCOPE_API_KEY")
    personal = {
        "version": 0, "enabled": True, "provider": "custom", "base_url": "https://example.com/v1",
        "model": "my-model", "api_key": "my-personal-key",
    }
    assert alice.put("/api/me/model", headers=ALICE, json=personal).status_code == 200
    status = alice.get(STATUS).json()
    assert status["personal"] and status["provider_host"] == "example.com"
    assert status["asr_configured"] is has_asr
    assert not bob.get(STATUS).json()["personal"]
    bilibili.resolve.return_value = AUDIO
    task = finished(alice, start(alice, model_version=status["model_version"]))
    if has_asr:
        speech.transcribe.assert_awaited_once()
        assert speech.transcribe.await_args.kwargs["api_key"] == KEY
    else:
        assert task["status"] == "failed" and "语音识别" in task["message"]
        assert alice.get(STATUS).json()["calls"] == 0
        speech.transcribe.assert_not_awaited()
        bailian.stream.assert_not_called()
        bilibili.resolve.return_value = CAPTIONS
        task = finished(alice, start(alice, model_version=status["model_version"]))
    assert task["status"] == "completed"
    assert alice.get(STATUS).json()["calls"] == 1
    bailian.stream.assert_called_once_with(
        api_key=personal["api_key"], model=personal["model"], base_url=personal["base_url"],
        text=TRANSCRIPT if has_asr else CAPTIONS.transcript, template=PAYLOAD["template"],
        instructions=PAYLOAD["instructions"],
    )
    assert all(value not in alice.get("/api/tasks").text for value in (KEY, personal["api_key"]))


def test_video_rejects_stale_destination_and_keeps_accepted_snapshot(clients):
    alice = clients[0]
    personal = {
        "version": 0, "enabled": True, "provider": "custom", "base_url": "https://first.example.com/v1",
        "model": "model", "api_key": "test-first-key",
    }
    assert alice.put("/api/me/model", headers=ALICE, json=personal).status_code == 200
    seen = alice.get(STATUS).json()["model_version"]
    switched = {**personal, "version": seen, "base_url": "https://next.example.com/v1", "api_key": "test-next-key"}
    assert alice.put("/api/me/model", headers=ALICE, json=switched).status_code == 200
    for headers in (ALICE, {**ALICE, "X-Expected-Model-Version": str(seen)}):
        result = alice.post(GENERATE, headers=headers, json=PAYLOAD)
        assert result.status_code == 409 and result.json() == {"detail": "Model changed"}
    assert alice.get("/api/tasks").json() == [] and alice.get(STATUS).json()["calls"] == 0
    bilibili.resolve.assert_not_awaited()
    bailian.stream.assert_not_called()

    # Settings changed after submission must not reroute an already accepted task.
    release = Event()

    async def resolve(url):
        while not release.is_set():
            await asyncio.sleep(0.01)
        return CAPTIONS

    bilibili.resolve.side_effect = resolve
    current = alice.get(STATUS).json()["model_version"]
    path = start(alice, model_version=current)
    try:
        assert alice.put("/api/me/model", headers=ALICE, json={**personal, "version": current}).status_code == 200
    finally:
        release.set()
    assert finished(alice, path)["status"] == "completed"
    assert bailian.stream.call_args.kwargs["base_url"] == switched["base_url"]
    assert bailian.stream.call_args.kwargs["api_key"] == switched["api_key"]


def test_regenerate_from_saved_asr_even_after_task_removal(clients):
    alice, bob, _ = clients
    bilibili.resolve.return_value = AUDIO
    path = start(alice)
    first = finished(alice, path)
    original = first["note_id"]
    assert alice.delete(path, headers=ALICE).status_code == 204
    params = {
        **PAYLOAD, "url": CANONICAL, "source_note_id": original, "allow_asr": False,
        "note_type": "详细笔记", "template_id": "detailed", "template": "按时间整理。",
    }
    assert bob.post(GENERATE, headers=BOB, json=params).status_code == 404
    wrong_part = {**params, "url": CANONICAL.replace("?p=2", "?p=3")}
    assert alice.post(GENERATE, headers=ALICE, json=wrong_part).status_code == 409
    assert alice.get("/api/tasks").json() == []
    response = alice.post(GENERATE, headers=ALICE, json=params)
    assert response.status_code == 202
    second = finished(alice, "/api/tasks/" + response.json()["id"])
    assert second["status"] == "completed" and second["note_id"] != original
    assert len(alice.get("/api/notes").json()) == 2
    assert alice.get(STATUS).json()["calls"] == 2 and bob.get(STATUS).json()["calls"] == 0
    bilibili.resolve.assert_awaited_once()
    speech.transcribe.assert_awaited_once()
    assert bailian.stream.call_count == 2
    assert bailian.stream.call_args.kwargs["template"] == params["template"]
    assert bailian.stream.call_args.kwargs["text"] == TRANSCRIPT
    saved = alice.get("/api/notes/" + second["note_id"] + "/source", headers=ALICE).json()
    assert saved["transcript"] == TRANSCRIPT and saved["kind"] == "asr"
    assert saved["template_id"] == "detailed"


def test_large_captions_split_and_meter_as_one_task(clients):
    alice, _, _ = clients
    text = "\n".join(f"[00:{i // 60:02d}:{i % 60:02d}] " + "课程要点" * 25 for i in range(650))
    bilibili.resolve.return_value = bilibili.Video("长视频", CANONICAL, 700, transcript=text)
    set_limit(1)
    task = finished(alice, start(alice))
    assert task["status"] == "completed"
    assert bailian.stream.call_count > 2
    usage = alice.get(STATUS).json()
    assert usage["calls"] == usage["metered_calls"] == 1
    assert usage["total_tokens"] == USAGE["total_tokens"] * bailian.stream.call_count
    source = alice.get("/api/notes/" + task["note_id"] + "/source", headers=ALICE)
    assert source.json()["transcript"] == text
    assert len(alice.get("/api/notes").json()) == 1


@pytest.mark.parametrize("interrupted", [True, False])
def test_partial_usage_preserves_returned_tokens_without_marking_job_fully_metered(clients, interrupted):
    alice, _, _ = clients
    text = "[00:00:00] " + "甲" * 7000 + "\n[00:01:00] " + "乙" * 7000
    bilibili.resolve.return_value = bilibili.Video("测试", CANONICAL, 120, transcript=text)

    async def stream(**kwargs):
        yield {"type": "delta", "text": "# 章节\n章节内容"}
        if bailian.stream.call_count == 2 and interrupted:
            return
        yield {"type": "done", "usage": None if bailian.stream.call_count == 2 else USAGE}

    bailian.stream.side_effect = stream
    task = finished(alice, start(alice, note_type="精华速读", template_id="custom-brief"))
    usage = alice.get(STATUS).json()
    assert usage["calls"] == 1 and usage["metered_calls"] == 0
    assert usage["total_tokens"] == (1 if interrupted else 2) * USAGE["total_tokens"]
    notes = alice.get("/api/notes").json()
    if interrupted:
        assert task["status"] == "failed" and not notes
    else:
        # A personal template with the same name as the brief preset keeps chapter details.
        assert task["status"] == "completed"
        assert "## [00:01:00] 章节" in notes[0]["content"]
