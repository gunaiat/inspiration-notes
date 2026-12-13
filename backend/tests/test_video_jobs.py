"""Run the background video worker with real accounts and SQLite, but no external calls."""

import asyncio
from contextlib import closing
from threading import Event
from time import monotonic, sleep
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from app import ai_usage, bailian, bilibili, frames, speech, tasks, video_jobs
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
    async def transcribe(url, *, api_key, on_progress, **kwargs):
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
    path = start(alice)
    task = finished(alice, path)
    assert task["status"] == "failed" and "note_id" not in task and "private-db-error" not in task["message"]
    assert alice.get("/api/notes").json() == []
    # Retrying a local write failure reuses the complete, already paid-for final result.
    with closing(connect()) as db, db:
        db.execute("DROP TRIGGER refuse_completion")
    assert alice.post(path + "/resume", headers=ALICE).status_code == 202
    assert finished(alice, path)["status"] == "completed"
    assert alice.get(STATUS).json()["metered_calls"] == 1
    bailian.stream.assert_called_once()
    bilibili.resolve.assert_awaited_once()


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


@pytest.mark.parametrize("mode", ["off", "success", "too-large", "busy"])
def test_optional_illustrations_are_saved_atomically_without_an_extra_model_call(clients, monkeypatch, mode):
    alice, bob, _ = clients
    scan = AsyncMock(return_value=[(0, b"first"), (12, b"second")])
    if mode in ("too-large", "busy"):
        scan.side_effect = HTTPException(413 if mode == "too-large" else 429, "private-url")
    monkeypatch.setattr(frames, "extract_images", scan)
    task = finished(alice, start(alice, auto_frames=mode != "off"))
    assert task["status"] == "completed" and not task["resumable"]
    url = "/api/notes/" + task["note_id"] + "/frames"
    assert bob.get(url, headers=BOB).status_code == 404
    items = alice.get(url, headers=ALICE).json()
    if mode == "success":
        assert [(item["seconds"], item["kind"]) for item in items] == [(0, "auto"), (12, "auto")]
        assert alice.get(url + "/" + items[1]["id"]).content == b"second"
    else:
        assert items == []
    if mode == "off":
        scan.assert_not_awaited()
    else:
        scan.assert_awaited_once()
        assert scan.await_args.args[2].url == CANONICAL
    if mode in ("too-large", "busy"):
        assert "正文已保存" in task["message"] and "private-url" not in task["message"]
    assert alice.get(STATUS).json()["calls"] == bailian.stream.call_count == 1


def test_cancel_during_illustration_scan_resumes_without_repeating_model_generation(clients, monkeypatch):
    alice = clients[0]
    entered = Event()

    async def waiting(*args):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(frames, "extract_images", waiting)
    path = start(alice, auto_frames=True)
    assert entered.wait(5)
    assert alice.post(path + "/cancel", headers=ALICE).status_code == 200
    assert finished(alice, path)["resumable"] and not alice.get("/api/notes").json()
    monkeypatch.setattr(frames, "extract_images", AsyncMock(return_value=[(0, b"frame")]))
    assert alice.post(path + "/resume", headers=ALICE).status_code == 202
    assert finished(alice, path)["status"] == "completed"
    assert alice.get(STATUS).json()["calls"] == bailian.stream.call_count == 1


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


@pytest.mark.parametrize("failed_call", [2, 3], ids=["chapter", "summary"])
def test_resume_uses_only_validated_chapters_and_keeps_one_quota_slot(clients, failed_call):
    alice, bob, guest = clients
    set_limit(1)
    transcript = "[00:00:00] " + "甲" * 7000 + "\n[00:01:00] " + "乙" * 7000
    bilibili.resolve.return_value = bilibili.Video("测试", CANONICAL, 120, transcript=transcript)

    async def stream(**kwargs):
        n = bailian.stream.call_count
        yield {"type": "delta", "text": f"# 小节{n}\n私有正文{n}"}
        if n != failed_call:
            yield {"type": "done", "usage": USAGE}

    bailian.stream.side_effect = stream
    path = start(alice)
    failed = finished(alice, path)
    assert failed["status"] == "failed" and failed["resumable"]
    assert failed["completed_chapters"] == failed_call - 1
    assert failed["total_tokens"] == 100 * (failed_call - 1) and failed["usage_incomplete"]
    assert alice.get("/api/notes").json() == []
    with closing(connect()) as db, db:
        dumped = "\n".join(db.iterdump())
        assert all(secret not in dumped for secret in (PAYLOAD["instructions"], KEY, transcript, "私有正文"))
        # Simulate a hard shutdown while the next paid request was in flight.
        db.execute("UPDATE tasks SET status='generating' WHERE id=?", (failed["id"],))
        db.execute("UPDATE video_progress SET elapsed=8, running_since=1 WHERE task_id=?", (failed["id"],))
    video_jobs._recover()
    recovered = alice.get(path).json()
    assert recovered["elapsed_seconds"] == 8 and recovered["resumable"]
    assert "重启" in recovered["message"] and bailian.stream.call_count == failed_call
    for client, headers, status in ((guest, ALICE, 401), (alice, {}, 422), (alice, BOB, 409), (bob, BOB, 404)):
        assert client.post(path + "/resume", headers=headers).status_code == status
    response = alice.post(path + "/resume", headers=ALICE)
    assert response.status_code == 202 and response.json()["id"] == failed["id"]
    done = finished(alice, path)
    assert done["status"] == "completed" and not done["resumable"]
    assert done["completed_chapters"] == 2 and done["elapsed_seconds"] >= 8
    assert alice.post(path + "/resume", headers=ALICE).status_code == 409
    assert bailian.stream.call_count == 4
    calls = [call.kwargs["text"] for call in bailian.stream.call_args_list]
    assert calls[failed_call - 1] == calls[failed_call]
    bilibili.resolve.assert_awaited_once()
    [note] = alice.get("/api/notes").json()
    assert "私有正文1" in note["content"] and f"私有正文{failed_call}" not in note["content"]
    usage = alice.get(STATUS).json()
    assert usage["calls"] == 1 and usage["metered_calls"] == 0
    assert usage["total_tokens"] == done["total_tokens"] == 300
    with closing(connect()) as db:
        assert not db.execute("SELECT * FROM video_checkpoints").fetchall()


def test_resume_cancelled_precise_asr_reuses_completed_audio_and_original_source(clients):
    alice, _, _ = clients
    set_limit(1)
    paused = Event()
    bilibili.resolve.return_value = AUDIO

    async def transcribe(url, *, completed, on_progress, on_checkpoint, precise, **kwargs):
        assert precise and url == AUDIO.audio_url
        if not completed:
            await on_progress(1, 2)
            await on_checkpoint(1, "checksum\n第一段")
            paused.set()
            await asyncio.Future()
        assert completed == {1: "checksum\n第一段"}
        await on_progress(2, 2)
        await on_checkpoint(2, "checksum\n第二段")
        return "[00:00:01] 第一段\n[00:00:05] 第二段"

    speech.transcribe.side_effect = transcribe
    path = start(alice, precise_asr=True)
    assert paused.wait(5)
    assert alice.post(path + "/resume", headers=ALICE).status_code == 409
    assert alice.post(path + "/cancel", headers=ALICE).status_code == 200
    stopped = finished(alice, path)
    assert stopped["resumable"] and stopped["completed_asr"] == 1
    assert alice.post(path + "/resume", headers=ALICE).status_code == 202
    done = finished(alice, path)
    assert done["completed_asr"] == 2 and done["status"] == "completed"
    assert alice.get(STATUS).json()["calls"] == 1
    assert bilibili.resolve.await_args.args == (CANONICAL,)
    source = "/api/notes/" + done["note_id"] + "/source"
    assert alice.get(source, headers=ALICE).json()["precise"]
    edit = {"index": 0, "text": "最初修订", "expected_version": 0}
    assert alice.patch(source, headers=ALICE, json=edit).status_code == 200
    set_limit(2)
    success = bailian.stream.side_effect
    bailian.stream.side_effect = bailian.GenerationError("暂时不可用")
    payload = {**PAYLOAD, "url": CANONICAL, "source_note_id": done["note_id"]}
    response = alice.post(GENERATE, headers=ALICE, json=payload)
    path = "/api/tasks/" + response.json()["id"]
    assert finished(alice, path)["resumable"]
    assert "最初修订" in bailian.stream.call_args.kwargs["text"]
    # Later edits must not silently change the inputs to an already started job.
    edit.update(text="后续修订", expected_version=1)
    assert alice.patch(source, headers=ALICE, json=edit).status_code == 200
    bailian.stream.side_effect = success
    assert alice.post(path + "/resume", headers=ALICE).status_code == 202
    copy = finished(alice, path)
    assert copy["status"] == "completed" and "最初修订" in bailian.stream.call_args.kwargs["text"]
    stored = alice.get("/api/notes/" + copy["note_id"] + "/source", headers=ALICE).json()
    assert stored["precise"] and "最初修订" in stored["transcript"]
    assert speech.transcribe.await_count == 2


def test_resume_checks_model_quota_and_encrypted_data_then_delete_clears_progress(clients, monkeypatch):
    alice, _, _ = clients
    bilibili.resolve.side_effect = bilibili.VideoError("服务暂时不可用")
    path = start(alice)
    assert finished(alice, path)["resumable"]
    assert alice.get(STATUS).json()["calls"] == 0
    set_limit(0)
    assert alice.post(path + "/resume", headers=ALICE).status_code == 429
    set_limit(1)
    monkeypatch.setenv("INSPIRATION_AI_MODEL", "other-model")
    stale = alice.post(path + "/resume", headers=ALICE)
    assert stale.status_code == 409 and stale.json()["detail"] == "Model changed"
    with closing(connect()) as db, db:
        db.execute("UPDATE video_checkpoints SET ciphertext=x'01'")
    assert alice.post(path + "/resume", headers=ALICE).status_code == 409
    assert alice.delete(path, headers=ALICE).status_code == 204
    assert alice.post(path + "/resume", headers=ALICE).status_code == 404
    bilibili.resolve.assert_awaited_once()
    bailian.stream.assert_not_called()
    with closing(connect()) as db:
        for table in ("video_progress", "video_checkpoints"):
            assert not db.execute(f"SELECT * FROM {table}").fetchall()


def test_resume_and_new_submit_cannot_launch_duplicate_paid_work(clients):
    alice = clients[0]
    entered, release = Event(), Event()

    async def resolve(url):
        if bilibili.resolve.await_count == 1:
            raise bilibili.VideoError("临时错误")
        entered.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        return CAPTIONS

    bilibili.resolve.side_effect = resolve
    path = start(alice)
    assert finished(alice, path)["status"] == "failed"
    assert alice.post(path + "/resume", headers=ALICE).status_code == 202
    try:
        assert entered.wait(5)
        assert alice.post(path + "/resume", headers=ALICE).status_code == 409
        assert alice.post(GENERATE, headers=ALICE, json=PAYLOAD).status_code == 409
        assert alice.delete(path, headers=ALICE).status_code == 409
    finally:
        release.set()
    task = finished(alice, path)
    assert task["status"] == "completed"
    assert alice.get("/api/tasks").json() == [task]
    assert alice.get(STATUS).json()["calls"] == 1
    bailian.stream.assert_called_once()
