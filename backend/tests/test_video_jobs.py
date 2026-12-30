"""Run the background video worker with real accounts and SQLite, but no external calls."""

import asyncio
from contextlib import closing
from threading import Event
from time import monotonic, sleep
from unittest.mock import AsyncMock, Mock

import pytest

from app import ai_usage, bailian, bilibili, speech, tasks, video_cache, video_jobs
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
        yield {"type": "delta", "text": "## 要点 [00:00:03]\n函数的定义。"}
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
    assert task["model"]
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
        api_key=KEY, model="test-note-model", base_url=None, text="私人字幕" if video.transcript else "语音识别原文\n第二段",
        template=PAYLOAD["template"], instructions=PAYLOAD["instructions"],
    )
    note_path = "/api/notes/" + task["note_id"]
    note = alice.get(note_path).json()
    assert note["title"] == "函数入门"
    assert note["content"] == f"视频来源：<{CANONICAL}>\n\n## 要点\n\n函数的定义。"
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


def test_deleting_a_note_removes_its_task_source_and_progress_without_refunding_usage(clients):
    alice, _, _ = clients
    path = start(alice)
    task = finished(alice, path)
    note_path = "/api/notes/" + task["note_id"]
    version = alice.get(note_path, headers=ALICE).json()["updated_at"]
    assert alice.delete(note_path, headers=ALICE, params={"expected_updated_at": version}).status_code == 204
    assert alice.get(note_path + "/source", headers=ALICE).status_code == 404
    assert alice.get(path, headers=ALICE).status_code == 404
    assert alice.get("/api/tasks").json() == alice.get("/api/notes").json() == []
    assert alice.get(STATUS).json()["calls"] == 1
    with closing(connect()) as db:
        assert not db.execute("SELECT 1 FROM video_progress WHERE task_id=?", (task["id"],)).fetchone()
        assert not db.execute("SELECT 1 FROM note_sources WHERE note_id=?", (task["note_id"],)).fetchone()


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
    assert task["model"] == personal["model"]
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
        text="语音识别原文\n第二段" if has_asr else "私人字幕", template=PAYLOAD["template"],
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
    assert bailian.stream.call_args.kwargs["text"] == "语音识别原文\n第二段"
    saved = alice.get("/api/notes/" + second["note_id"] + "/source", headers=ALICE).json()
    assert saved["transcript"] == TRANSCRIPT and saved["kind"] == "asr"
    assert saved["template_id"] == "detailed"


@pytest.mark.parametrize("source_mode", ["auto", "1234567890abcdef"])
def test_ordinary_public_captions_preserve_repeated_practice_lines(clients, source_mode):
    alice = clients[0]
    transcript = "[00:00:03] 请跟我再读一遍\n[00:00:05] 请跟我再读一遍"
    bilibili.resolve.return_value = bilibili.Video("跟读练习", CANONICAL, 30, transcript=transcript)
    task = finished(alice, start(alice, source_mode=source_mode))
    assert task["status"] == "completed", task
    saved = alice.get("/api/notes/" + task["note_id"] + "/source", headers=ALICE).json()
    assert saved["transcript"] == transcript
    assert bailian.stream.call_args.kwargs["text"] == "请跟我再读一遍\n请跟我再读一遍"
    speech.transcribe.assert_not_awaited()


@pytest.mark.parametrize("speech_result", ["", "[00:00:45] 中间的讲解"])
def test_repair_uses_specific_track_and_excludes_private_result_from_cache(clients, speech_result):
    alice = clients[0]
    original = "[00:00:03] 开场\n[00:01:00] 一段内容\n[00:01:00] 一段内容"

    async def resolve(link, *, source, ranges):
        if source == "asr":
            assert link == CANONICAL and ranges == ((8, 58),)
            return AUDIO
        assert source == "1234567890abcdef" and not ranges
        return bilibili.Video("标题", CANONICAL, 240, transcript=original)

    async def recognize(url, *, on_progress, ranges, allow_silence, **options):
        assert url == AUDIO.audio_url and ranges == ((8, 58),) and allow_silence
        await on_progress(1, 1)
        return speech_result

    bilibili.resolve.side_effect = resolve
    speech.transcribe.side_effect = recognize
    job = start(alice, template_id="course", instructions="", source_mode="1234567890abcdef", repair_ranges=[[8, 58]])
    task = finished(alice, job)
    assert task["status"] == "completed" and alice.get(STATUS).json()["calls"] == 1, task
    saved = alice.get("/api/notes/" + task["note_id"] + "/source", headers=ALICE).json()
    assert saved["transcript"] == "\n".join(filter(None, ["[00:00:03] 开场", speech_result, "[00:01:00] 一段内容"]))
    assert saved["provenance"]["repairs"] == [[8, 58]]
    speech.transcribe.assert_awaited_once()
    with closing(connect()) as db:
        video_cache._ensure(db)
        assert not db.execute("SELECT 1 FROM system_video_sources").fetchone()


def test_unapproved_or_stale_repairs_cannot_trigger_paid_requests(clients):
    alice = clients[0]
    for bad in ({"source_mode": "asr"}, {"source_mode": "auto"}, {"precise_asr": False},
                {"repair_ranges": [[3, 10], [9, 20]]}, {"cache_mode": "only"},
                {"supplement": {"media_url": "https://example.org/test.mp3"}}):
        result = alice.post(GENERATE, headers=ALICE, json={
            **PAYLOAD, "source_mode": "1234567890abcdef", "repair_ranges": [[8, 240]], **bad,
        })
        assert result.status_code == 422
    path = start(alice, source_mode="1234567890abcdef", repair_ranges=[[8, 239]])
    assert "重新检测" in finished(alice, path)["message"]
    # A selection made before the end guard was added needs fresh confirmation.
    bilibili.resolve.return_value = bilibili.Video("旧预览", CANONICAL, 240, transcript="[00:00:03] 开场\n[00:01:00] 内容")
    old = start(alice, source_mode="1234567890abcdef", repair_ranges=[[8, 60]])
    assert "重新检测" in finished(alice, old)["message"]
    assert alice.get(STATUS).json()["calls"] == 0
    speech.transcribe.assert_not_awaited()
    bailian.stream.assert_not_called()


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


def test_legacy_illustration_flag_only_produces_text(clients):
    alice = clients[0]
    bilibili.resolve.return_value = AUDIO
    task = finished(alice, start(alice, auto_frames=True))
    assert task["status"] == "completed" and task["message"] == "笔记已保存"
    assert speech.transcribe.await_args.kwargs["precise"] is True
    path = "/api/notes/" + task["note_id"]
    assert alice.get(path + "/playback").status_code == 404
    assert alice.get(path + "/frames").status_code == 404
    assert alice.get(path).json()["model"] == "test-note-model"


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
        assert "## 章节" in notes[0]["content"] and "[00:" not in notes[0]["content"]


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


STANDARD = {
    "url": CANONICAL, "note_type": "课程笔记", "template_id": "course", "template": "按知识点分节。",
}


def test_slice_reuses_full_public_transcript_but_keeps_independent_result_and_source(clients, monkeypatch):
    from app import video_preview

    alice, bob, _ = clients
    monkeypatch.setattr(video_preview, "_recent", {})
    info = bilibili.Metadata("课程", "作者", "", (bilibili.Part(2, "课程", 240, CANONICAL),))
    monkeypatch.setattr(bilibili, "metadata", AsyncMock(return_value=(info, 2)))
    bilibili.resolve.return_value = AUDIO
    full = finished(alice, submit(alice))
    assert full["status"] == "completed"
    intervals = [[90, 120], [180, 215]]

    def preview(**overrides):
        return bob.post("/api/tasks/preview", headers=BOB, json={**STANDARD, **overrides}).json()["cache"]

    assert preview(ranges=intervals) == "source"
    assert preview(source_mode="asr", ranges=intervals) == "none"
    assert preview(ranges=[[10, 50]]) == "none"
    partial = finished(bob, submit(bob, BOB, ranges=intervals))
    assert partial["status"] == "completed" and partial["message"] != video_cache.HIT
    assert preview(ranges=intervals) == preview() == "full"
    assert preview(ranges=[[180, 214]]) == "source"
    reused = finished(alice, submit(alice, ranges=intervals, cache_mode="only"))
    assert reused["message"] == video_cache.HIT
    saved = alice.get("/api/notes/" + reused["note_id"] + "/source", headers=ALICE).json()
    assert saved["transcript"] == "[00:03:00] 第二段" and saved["duration"] == 240
    assert saved["selection"] == "[[90,120],[180,215]]"
    assert alice.get("/api/notes/" + full["note_id"] + "/source", headers=ALICE).json()["transcript"] == TRANSCRIPT
    bilibili.resolve.assert_awaited_once()
    speech.transcribe.assert_awaited_once()
    assert bailian.stream.call_count == 2


def test_track_and_speech_choices_do_not_cross_cache_and_private_glossary_is_isolated(clients):
    alice, bob, _ = clients
    track = "abcd0123456789ab"
    task = finished(alice, submit(alice, source_mode=track, ranges=[[1, 4]]))
    assert task["status"] == "completed"
    bilibili.resolve.assert_awaited_once_with(CANONICAL, source=track, ranges=((1, 4),))
    for extra in ({}, {"source_mode": track}, {"source_mode": "asr", "ranges": [[1, 4]]},
                  {"source_mode": track, "ranges": [[1, 4]], "glossary": "a=b"}):
        assert bob.post(GENERATE, headers=BOB, json={**STANDARD, "cache_mode": "only", **extra}).status_code == 409
    assert finished(bob, submit(bob, BOB, source_mode=track, ranges=[[1, 4]], cache_mode="only"))["message"] == video_cache.HIT
    bilibili.resolve.return_value = AUDIO
    assert finished(alice, submit(alice, source_mode="asr", ranges=[[0, 5]]))["status"] == "completed"
    assert speech.transcribe.call_args.kwargs["ranges"] == ((0, 5),)
    assert bilibili.resolve.call_args.kwargs["source"] == "asr"
    rules = "私人字幕=GitHub\n私人=测试\nGitHub=不可重复替换\n00=不能改时间"
    private = finished(alice, submit(alice, source_note_id=task["note_id"], glossary=rules))
    source = alice.get("/api/notes/" + private["note_id"] + "/source", headers=ALICE).json()
    assert source["transcript"] == "[00:00:03] GitHub" and source["selection"] == "[[1,4]]"
    assert alice.get("/api/notes/" + task["note_id"] + "/source", headers=ALICE).json()["transcript"] == CAPTIONS.transcript
    assert bob.post(GENERATE, headers=BOB, json={**STANDARD, "source_note_id": task["note_id"]}).status_code == 404
    fresh = finished(alice, submit(alice, source_mode="asr", fresh_audio=True, ranges=[[0, 5]]))
    assert fresh["message"] != video_cache.HIT and fresh["status"] == "completed"
    assert speech.transcribe.await_count == 2
    with closing(connect()) as db:
        assert all("GitHub" not in r[0] for r in db.execute("SELECT source FROM system_video_sources"))


def test_preview_tracks_saved_by_owner_dictionary_and_reject_bad_selections(clients, monkeypatch):
    alice, bob, guest = clients
    monkeypatch.setattr(bilibili, "caption_tracks", AsyncMock(return_value=(
        bilibili.CaptionTrack("a" * 16, "中文", True, "字幕示例"),)))
    url = "/api/tasks/tracks"
    params = {"url": CANONICAL, "ranges": [[2, 4]]}
    assert guest.post(url, headers=ALICE, json=params).status_code == 401
    assert alice.post(url, headers=BOB, json=params).status_code == 409
    assert bob.post(url, headers=BOB, json=params).json()["tracks"][0]["sample"] == "字幕示例"
    bilibili.caption_tracks.assert_awaited_once_with(CANONICAL, ranges=((2, 4),))
    for invalid in ({"ranges": [[2, 2]]}, {"ranges": [[1, 4], [3, 6]]}, {"ranges": [[0, 7201]]},
                    {"ranges": [[False, 42]]}, {"ranges": [[1.3, 45]]}, {"ranges": [[1, 360000]]},
                    {"source_mode": "https://example.org"}, {"glossary": "bad"}, {"glossary": "a=b\na=c"}):
        assert alice.post(GENERATE, headers=ALICE, json={**STANDARD, **invalid}).status_code == 422
    endpoint = "/api/tasks/glossary"
    update = {"glossary": "给特=Git", "revision": 0}
    assert alice.put(endpoint, headers=ALICE, json=update).json()["revision"] == 1
    assert alice.put(endpoint, headers=ALICE, json=update).status_code == 409
    assert bob.get(endpoint, headers=BOB).json() == {"glossary": "", "revision": 0}
    assert alice.get(endpoint, headers=ALICE).json()["glossary"] == update["glossary"]
    assert alice.get(STATUS).json()["calls"] == 0
    note_id = finished(alice, submit(alice))["note_id"]
    saved = alice.post(url, headers=ALICE, json=params).json()["saved"]
    assert saved[0]["note_id"] == note_id and saved[0]["sample"] == CAPTIONS.transcript
    assert not bob.post(url, headers=BOB, json=params).json()["saved"]
    assert saved[0]["version"] == 0
    assert alice.post(GENERATE, headers=ALICE, json={
        **STANDARD, "source_note_id": note_id, "expected_source_version": 1,
    }).status_code == 409
    reused = finished(alice, submit(alice, source_note_id=note_id, expected_source_version=0, ranges=params["ranges"]))
    assert reused["status"] == "completed"
    assert alice.post(GENERATE, headers=ALICE, json={
        **STANDARD, "source_note_id": note_id, "ranges": [[15, 35]],
    }).status_code == 409
    bilibili.resolve.assert_awaited_once()


def test_reuse_p1_alias_but_not_coarse_audio_in_clips(clients, monkeypatch):
    alice = clients[0]
    url = CANONICAL.partition("?")[0]
    bilibili.resolve.return_value = bilibili.Video("P1", url + "?p=1", 240, audio_url=AUDIO.audio_url)
    monkeypatch.setattr(bilibili, "caption_tracks", AsyncMock(return_value=()))
    note_id = finished(alice, submit(alice, url=url + "?p=1", precise_asr=False))["note_id"]
    saved = alice.post("/api/tasks/tracks", headers=ALICE, json={"url": url}).json()["saved"]
    assert saved[0]["note_id"] == note_id
    subset = {"url": url, "ranges": [[0, 5]]}
    assert not alice.post("/api/tasks/tracks", headers=ALICE, json=subset).json()["saved"]
    assert alice.post(GENERATE, headers=ALICE, json={
        **STANDARD, **subset, "source_note_id": note_id,
    }).status_code == 409
    assert finished(alice, submit(alice, source_note_id=note_id, url=url))["status"] == "completed"
    speech.transcribe.assert_awaited_once()


def test_v3_resume_uses_frozen_layout_after_account_preferences_change(clients):
    alice = clients[0]
    original = bailian.stream.side_effect

    async def interrupted(**kwargs):
        raise bailian.GenerationError("模拟中断")
        yield

    bailian.stream.side_effect = interrupted
    path = submit(alice, prompt_version=3, detail="detailed", writing={"tables": "avoid", "timestamps": True})
    assert finished(alice, path)["status"] == "failed"
    prefs = {"revision": 0, "detail": "concise", "writing": {"tables": "prefer"}}
    assert alice.put("/api/video-preferences", headers=ALICE, json=prefs).status_code == 200
    bailian.stream.side_effect = original
    assert alice.post(path + "/resume", headers=ALICE).status_code == 202
    done = finished(alice, path)
    assert done["status"] == "completed"
    assert "尽量不用表格" in bailian.stream.call_args.kwargs["instructions"]
    assert alice.get(STATUS).json()["calls"] == 1
    saved = alice.get("/api/notes/" + done["note_id"] + "/source", headers=ALICE).json()
    assert saved["timestamps"] and saved["detail"] == "detailed"


def test_v3_cache_only_matches_same_writing_preferences_and_reuses_public_source(clients):
    alice, bob, _ = clients
    options = {**STANDARD, "prompt_version": 3, "detail": "detailed", "writing": {"tables": "avoid"}}
    first = finished(alice, submit(alice, **options))
    assert first["status"] == "completed"
    assert "尽量不用表格" in bailian.stream.call_args.kwargs["instructions"]
    assert bailian.stream.call_args.kwargs["custom_layout"]
    source = alice.get("/api/notes/" + first["note_id"] + "/source", headers=ALICE).json()
    assert source["detail"] == "detailed" and source["prompt_version"] == 3 and not source["timestamps"]
    free = {**options, "cache_mode": "only"}
    hit = finished(bob, submit(bob, BOB, **free))
    assert hit["message"] == video_cache.HIT and hit["note_id"] != first["note_id"]
    changed = {**options, "writing": {"tables": "avoid", "timestamps": True}}
    for unsafe in (changed, {**options, "prompt_version": 2}, {**options, "instructions": "私人要求"}):
        assert bob.post(GENERATE, headers=BOB, json={**unsafe, "cache_mode": "only"}).status_code == 409
    assert bob.get(STATUS).json()["calls"] == 0
    new = finished(bob, submit(bob, BOB, **changed))
    assert new["status"] == "completed" and new["message"] != video_cache.HIT
    assert bob.get("/api/notes/" + new["note_id"] + "/source", headers=BOB).json()["timestamps"]
    assert bilibili.resolve.await_count == 1 and bailian.stream.call_count == 2


def submit(client, headers=ALICE, *, version=0, **changes):
    result = client.post(GENERATE, headers={**headers, "X-Expected-Model-Version": str(version)},
                         json={**STANDARD, **changes})
    assert result.status_code == 202
    return "/api/tasks/" + result.json()["id"]


@pytest.mark.parametrize("url", ["https://b23.tv/demo", "https://www.bilibili.com/video/av3/?p=2"])
def test_previewed_alias_can_be_reopened_after_metadata_expires_offline(clients, monkeypatch, url):
    from app import video_preview

    alice, bob, _ = clients
    monkeypatch.setattr(video_preview, "_recent", {})
    metadata = bilibili.Metadata("公开课", "老师", "", (bilibili.Part(2, "下篇", 240, CANONICAL),))
    lookup = AsyncMock(return_value=(metadata, 2))
    monkeypatch.setattr(bilibili, "metadata", lookup)
    body = {**STANDARD, "url": url, "prompt_version": 2}
    first = alice.post("/api/tasks/preview", headers=ALICE, json=body).json()
    assert first["cache"] == "none" and first["url"] == CANONICAL
    assert finished(alice, submit(alice, **body))["status"] == "completed"
    video_preview._recent.clear()
    lookup.side_effect = bilibili.ConnectionFailure("offline")
    second = bob.post("/api/tasks/preview", headers=BOB, json=body).json()
    assert second["offline"] and second["cache"] == "full" and second["url"] == CANONICAL
    assert not second["notes"]
    assert bob.get(STATUS).json()["calls"] == 0


def test_external_preview_batch_course_and_cache_keep_video_id(clients, monkeypatch):
    from app import platforms, video_preview

    alice, bob, _ = clients
    monkeypatch.setattr(video_preview, "_recent", {})
    first, second = ["https://www.youtube.com/watch?v=" + c * 11 for c in ("a", "b")]

    async def metadata(url):
        return bilibili.Metadata(url[-1], "老师", "", (bilibili.Part(1, url[-1], 240, url),)), 1

    monkeypatch.setattr(platforms, "metadata", AsyncMock(side_effect=metadata))
    resolve = AsyncMock(return_value=bilibili.Video("a", first, 240, transcript="[00:00:03] 公开字幕"))
    monkeypatch.setattr(platforms, "resolve", resolve)
    alias = "https://youtu.be/aaaaaaaaaaa?si=private"

    def preview(url):
        return alice.post("/api/tasks/preview", headers=ALICE, json={**STANDARD, "url": url}).json()

    assert preview(alias)["url"] == first
    assert preview(second)["title"] == "b"
    item = finished(alice, submit(alice, url=alias))
    assert item["status"] == "completed" and item["url"] == first
    assert [s["stage"] for s in item["stages"]] == ["resolve", "write", "save"]
    assert preview(first)["notes"][0]["id"] == item["note_id"]
    assert not preview(second)["notes"] and preview(second)["cache"] == "none"
    plan = alice.post("/api/video-batches/preview", headers={**ALICE, "X-Expected-Model-Version": "0"},
                      json={**STANDARD, "url": alias}).json()
    assert len(plan) == 1 and plan[0]["url"] == first and plan[0]["existing"] and plan[0]["free"]
    course = alice.post("/api/courses", headers=ALICE, json={"url": alias}).json()
    assert course["lessons"][0]["url"] == first and course["lessons"][0]["note_id"] == item["note_id"]
    reused = finished(bob, submit(bob, BOB, url=first, cache_mode="only"))
    assert reused["message"] == video_cache.HIT and reused["note_id"] != item["note_id"]
    assert [s["stage"] for s in reused["stages"]] == ["resolve", "save"]
    resolve.assert_awaited_once_with(first)
    bilibili.resolve.assert_not_awaited()
    assert bob.get(STATUS).json()["calls"] == 0


def test_solo_pause_is_private_and_retains_source_and_time(clients):
    alice, bob, _ = clients
    entered = Event()
    original = bailian.stream.side_effect

    async def hold(**kwargs):
        entered.set()
        await asyncio.Event().wait()
        yield

    bailian.stream.side_effect = hold
    path = start(alice)
    try:
        assert entered.wait(4)
        assert bob.post(path + "/pause", headers=BOB).status_code == 404
        assert alice.post(path + "/pause", headers=BOB).status_code == 409
        paused = alice.post(path + "/pause", headers=ALICE).json()
        assert paused["status"] == "paused" and paused["resumable"]
        assert paused["stages"][-1]["stage"] == "write" and not paused.get("needs_file")
        assert not alice.get("/api/notes").json()
        video_jobs._recover()
        assert alice.get(path).json() == paused
    finally:
        bailian.stream.side_effect = original
    assert alice.post(path + "/resume", headers=ALICE).status_code == 202
    item = finished(alice, path)
    assert item["status"] == "completed" and item["elapsed_seconds"] >= paused["elapsed_seconds"]
    assert alice.get(STATUS).json()["calls"] == 1
    bilibili.resolve.assert_awaited_once()
    assert alice.delete(path, headers=ALICE).status_code == 204
    with closing(connect()) as db:
        assert not db.execute("SELECT 1 FROM video_activity WHERE task_id=?", (item["id"],)).fetchone()


def test_network_recovery_only_before_billable_work(clients):
    alice = clients[0]
    bilibili.resolve.side_effect = [bilibili.ConnectionFailure("连接超时"), CAPTIONS]
    bailian.stream.side_effect = bailian.GenerationError("模型服务请求受限，请检查额度。")
    failed = finished(alice, start(alice))
    assert failed["status"] == "failed" and failed["error_code"] == "quota"
    assert failed["stages"][-1]["stage"] == "write"
    assert bilibili.resolve.await_count == 2
    bailian.stream.assert_called_once()


def test_cache_rewrites_independent_copies_and_never_reads_user_edits(clients, monkeypatch):
    alice, bob, _ = clients
    bilibili.resolve.return_value = AUDIO
    set_limit(1)
    first_path = submit(alice, url=PAYLOAD["url"])
    first = finished(alice, first_path)
    assert speech.transcribe.await_args.kwargs["precise"] is True
    private = "/api/notes/" + first["note_id"]
    original = alice.get(private).json()
    change = {"title": "私人标题", "content": "个人正文", "expected_updated_at": original["updated_at"], "model": "spoof"}
    assert alice.put(private, headers=ALICE, json=change).json()["model"] == "test-note-model"
    edit = {"index": 0, "text": "个人校对", "expected_version": 0}
    assert alice.patch(private + "/source", headers=ALICE, json=edit).status_code == 200
    assert alice.delete(first_path, headers=ALICE).status_code == 204

    monkeypatch.setenv("INSPIRATION_AI_MODEL", "new-default")
    bilibili.resolve.side_effect = AssertionError("Cached links must work offline")
    ids = {first["note_id"]}
    for client, headers, url in [(alice, ALICE, PAYLOAD["url"]), (bob, BOB, CANONICAL + "&t=10&spm_id_from=private")]:
        hit = finished(client, submit(client, headers, url=url))
        assert hit["message"] == "已复用系统缓存，笔记已保存" and hit["total_tokens"] == 0
        assert hit["model"] == original["model"] == "test-note-model"
        assert hit["note_id"] not in ids
        ids.add(hit["note_id"])
        path = "/api/notes/" + hit["note_id"]
        copy = client.get(path).json()
        for key in ["title", "content", "model"]:
            assert copy[key] == original[key]
        source = client.get(path + "/source", headers=headers).json()
        assert source["version"] == 0 and source["transcript"] == TRANSCRIPT and source["precise"]
    assert alice.get(path).status_code == bob.get(private).status_code == 404
    assert bob.get(STATUS).json()["calls"] == bob.get(STATUS).json()["total_tokens"] == 0
    assert alice.get(STATUS).json()["calls"] == alice.get(STATUS).json()["metered_calls"] == 1
    assert bilibili.resolve.await_count == speech.transcribe.await_count == bailian.stream.call_count == 1


def test_cache_part_one_equivalence_and_new_type_reuses_only_transcript(clients):
    alice, bob, _ = clients
    url = CANONICAL.partition("?")[0]
    bilibili.resolve.return_value = bilibili.Video("上", url, 180, audio_url=AUDIO.audio_url)
    assert finished(alice, submit(alice, url=url))["status"] == "completed"
    first = finished(bob, submit(bob, BOB, url=url.replace("www.", "m.") + "?p=1&t=5"))
    assert "缓存" in first["message"]
    other = finished(bob, submit(bob, BOB, url=url, template_id="detailed", note_type="详细笔记", template="详细。"))
    assert "缓存" not in other["message"] and other["status"] == "completed"
    assert bailian.stream.call_args.kwargs["template"] == "详细。"
    assert speech.transcribe.await_count == bilibili.resolve.await_count == 1
    bilibili.resolve.return_value = CAPTIONS
    second = finished(bob, submit(bob, BOB))
    assert second["url"] == CANONICAL and second["status"] == "completed"
    assert bailian.stream.call_count == 3 and bilibili.resolve.await_count == 2


def test_layout_change_reuses_transcript_but_not_old_markdown(clients, monkeypatch):
    alice, bob, _ = clients
    bilibili.resolve.return_value = AUDIO
    with monkeypatch.context() as old:
        old.setattr(video_cache, "_FORMAT_VERSION", 1)
        assert finished(alice, submit(alice))["status"] == "completed"
    task = finished(bob, submit(bob, BOB))
    assert task["message"] == "笔记已保存"
    assert bilibili.resolve.await_count == speech.transcribe.await_count == 1
    assert "缓存" in finished(alice, submit(alice))["message"]
    assert bailian.stream.call_count == 2
    [note] = bob.get("/api/notes").json()
    assert "[00:" not in note["content"]
    assert bob.get(f"/api/notes/{note['id']}/source", headers=BOB).json()["transcript"] == TRANSCRIPT


def test_cache_only_never_starts_a_paid_call_and_refresh_reuses_only_public_transcript(clients):
    alice, bob, _ = clients
    options = {**STANDARD, "detail": "deep", "prompt_version": 2, "template_id": "technical"}
    free = {**options, "cache_mode": "only"}
    assert alice.post(GENERATE, headers=ALICE, json=free).status_code == 409
    assert not alice.get("/api/tasks").json()
    bilibili.resolve.assert_not_awaited()
    assert finished(alice, submit(alice, **options))["status"] == "completed"
    assert "反例" in bailian.stream.call_args.kwargs["instructions"]
    for changed in ({"instructions": "额外"}, {"prompt_version": 1}, {"detail": "concise"}, {"model_mode": "personal"}):
        assert bob.post(GENERATE, headers=BOB, json={**free, **changed}).status_code == 409
    hit = finished(bob, submit(bob, BOB, **free))
    assert hit["message"] == video_cache.HIT
    assert bob.get(STATUS).json()["calls"] == 0
    source = bob.get("/api/notes/" + hit["note_id"] + "/source", headers=BOB).json()
    assert source["detail"] == "deep" and source["prompt_version"] == 2
    new = finished(bob, submit(bob, BOB, **options, cache_mode="refresh"))
    assert new["message"] != video_cache.HIT and new["note_id"] != hit["note_id"]
    assert bilibili.resolve.await_count == 1 and bailian.stream.call_count == 2
    assert bob.get(STATUS).json()["calls"] == 1
    set_limit(1)
    assert alice.post(GENERATE, headers=ALICE, json={**options, "cache_mode": "refresh"}).status_code == 429
    assert finished(alice, submit(alice, **free))["message"] == video_cache.HIT


def test_temporary_model_choice_is_scoped_to_one_video_and_does_not_mix_asr_or_cache(clients):
    alice = clients[0]
    personal = {
        "version": 0, "enabled": True, "provider": "custom", "base_url": "https://example.com/v1",
        "model": "personal-note", "api_key": "my-personal-key",
        "asr": {"model": "personal-asr", "api_key": "my-asr-key"},
    }
    assert alice.put("/api/me/model", headers=ALICE, json=personal).is_success
    bilibili.resolve.return_value = AUDIO
    assert finished(alice, submit(alice, version=1, model_mode="system"))["model"] == "test-note-model"
    assert speech.transcribe.await_args.kwargs["api_key"] == KEY
    assert alice.get(STATUS).json()["personal"]
    switch = {**personal, "version": 1, "enabled": False}
    assert alice.put("/api/me/model", headers=ALICE, json=switch).is_success
    assert finished(alice, submit(alice, version=2, model_mode="personal"))["model"] == "personal-note"
    assert speech.transcribe.await_args.kwargs["api_key"] == "my-asr-key"
    assert not alice.get(STATUS).json()["personal"]
    assert finished(alice, submit(alice, version=2))["message"] == video_cache.HIT
    assert bailian.stream.call_count == 2


def test_cache_isolated_from_nonstandard_inputs_and_personal_models_in_both_directions(clients):
    alice, bob, _ = clients
    private = {"instructions": "私人要求"}
    custom = {"template_id": "my-own", "template": "私人模板"}
    modified = {"template": "改写过的提示词"}
    for data in (private, custom, modified, {}):
        task = finished(alice, submit(alice, **data))
        assert task["status"] == "completed" and "缓存" not in task["message"]
    assert "缓存" in finished(bob, submit(bob, BOB))["message"]
    for data in (private, custom, {"source_note_id": task["note_id"]}):
        assert "缓存" not in finished(alice, submit(alice, **data))["message"]
    personal = {
        "version": 0, "enabled": True, "provider": "custom", "base_url": "https://text.example.com/v1",
        "model": "test-note-model", "api_key": "my-private-key",
    }
    assert alice.put("/api/me/model", headers=ALICE, json=personal).is_success
    for _ in range(2):
        assert "缓存" not in finished(alice, submit(alice, version=1))["message"]
        assert bailian.stream.call_args.kwargs["api_key"] == personal["api_key"]
    assert bailian.stream.call_count == 9


def test_simultaneous_cache_requests_only_pay_once(clients):
    alice, bob, _ = clients
    entered, release = Event(), Event()

    async def stream(**kwargs):
        entered.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        yield {"type": "delta", "text": "# 同一视频\n完整正文"}
        yield {"type": "done", "usage": USAGE}

    bailian.stream.side_effect = stream
    first = submit(alice)
    try:
        assert entered.wait(5)
        other = submit(bob, BOB)
    finally:
        release.set()
    assert finished(alice, first)["status"] == "completed"
    assert "缓存" in finished(bob, other)["message"]
    assert bailian.stream.call_count == 1 and bob.get(STATUS).json()["calls"] == 0


def test_unverified_existing_notes_and_failed_tasks_never_seed_shared_results(clients):
    alice, bob, _ = clients
    manual = {"title": "手工笔记", "content": f"视频来源：<{CANONICAL}>\n\n个人内容", "model": "test-note-model"}
    assert alice.post("/api/notes", headers=ALICE, json=manual).status_code == 201
    success = bailian.stream.side_effect
    bailian.stream.side_effect = bailian.GenerationError("模拟失败")
    assert finished(alice, submit(alice))["status"] == "failed"
    bailian.stream.side_effect = success
    other = finished(bob, submit(bob, BOB))
    assert other["message"] == "笔记已保存" and other["total_tokens"] == 100
    assert "个人内容" not in bob.get("/api/notes").text
    assert "缓存" in finished(alice, submit(alice))["message"]
    assert bailian.stream.call_count == 2


def test_resume_after_final_checkpoint_uses_original_model_and_never_repeats_work(clients, monkeypatch):
    alice, bob, _ = clients
    real_save = video_jobs._save
    monkeypatch.setattr(video_jobs, "_save", Mock(side_effect=RuntimeError("interrupted before note commit")))
    path = submit(alice)
    assert finished(alice, path)["resumable"]
    assert not alice.get("/api/notes").json()
    monkeypatch.setattr(video_jobs, "_save", real_save)
    monkeypatch.setenv("INSPIRATION_AI_MODEL", "new-system-model")
    assert alice.post(path + "/resume", headers=ALICE).status_code == 202
    assert finished(alice, path)["status"] == "completed"
    assert "缓存" in finished(bob, submit(bob, BOB))["message"]
    for client in (alice, bob):
        [note] = client.get("/api/notes").json()
        assert note["model"] == "test-note-model"
    assert bailian.stream.call_count == 1


@pytest.mark.parametrize("custom", [False, True])
def test_no_subtitles_use_personal_asr_key_and_pin_destination_on_resume(clients, monkeypatch, custom):
    alice, _, _ = clients
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    asr = {"model": "personal-asr", "api_key": "private-transcription-key"}
    if custom:
        asr["base_url"] = "https://speech.example.com/v1"
    personal = {
        "version": 0, "enabled": True, "provider": "custom", "base_url": "https://text.example.com/v1",
        "model": "my-text", "api_key": "my-private-key", "asr": asr,
    }
    assert alice.put("/api/me/model", headers=ALICE, json=personal).status_code == 200
    status = alice.get(STATUS).json()
    assert status["asr_configured"] and status["asr_model"] == "personal-asr"
    assert status["asr_host"] == ("speech.example.com" if custom else "个人百炼")
    bilibili.resolve.return_value = AUDIO
    task = finished(alice, submit(alice, version=1))
    assert task["status"] == "completed"
    assert alice.get("/api/notes/" + task["note_id"]).json()["model"] == "my-text"
    kwargs = speech.transcribe.await_args.kwargs
    assert kwargs["api_key"] == asr["api_key"] and kwargs["base_url"] == asr.get("base_url")
    assert kwargs["model"] == asr["model"] and kwargs["precise"]
    assert bailian.stream.call_args.kwargs["api_key"] == personal["api_key"]
    speech.transcribe.side_effect = speech.SpeechError("服务异常")
    path = submit(alice, version=1)
    assert finished(alice, path)["resumable"]
    personal.update(version=1, asr={**asr, "model": "different"})
    assert alice.put("/api/me/model", headers=ALICE, json=personal).is_success
    assert alice.post(path + "/resume", headers=ALICE).status_code == 409
    with closing(connect()) as db:
        assert asr["api_key"] not in "\n".join(db.iterdump())
