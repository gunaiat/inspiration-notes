"""Real temporary media, FFmpeg splitting and SQLite; both paid services are offline."""

import asyncio
from contextlib import closing
from io import BytesIO
import subprocess
from threading import Event
from time import monotonic, sleep
from unittest.mock import AsyncMock, Mock
import wave

import imageio_ffmpeg
import pytest

from app import bailian, local_media, media_http, speech, tasks, video_cache, video_jobs
from app.database import connect

ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}
MEDIA = "/api/local-media"
TASKS = "/api/tasks"
PRESET = {"note_type": "课程笔记", "template_id": "course", "template": "请整理以下内容。"}


def audio(seconds=5):
    buffer = BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        output.writeframes(b"\0\0" * 16000 * seconds)
    return buffer.getvalue()


def stage(client, seconds=5):
    response = client.post(MEDIA, content=audio(seconds), headers={**ALICE, "X-File-Name": "lesson.wav"})
    assert response.status_code == 201, response.text
    return response.json()["url"]


def submit(client, url, **options):
    response = client.post(TASKS + "/generate", json={**PRESET, "url": url, **options}, headers=ALICE)
    assert response.status_code == 202, response.text
    return TASKS + "/" + response.json()["id"]


def finished(client, path):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        task = client.get(path).json()
        if task["status"] not in tasks.ACTIVE and task["id"] not in video_jobs._jobs:
            return task
        sleep(0.01)
    pytest.fail("Worker did not stop")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def stream(**options):
        yield {"type": "delta", "text": "# 课程总结\n\n个人学习笔记"}
        yield {"type": "done", "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}

    monkeypatch.setenv("DASHSCOPE_API_KEY", "local-offline")
    monkeypatch.setattr(bailian, "stream", Mock(side_effect=stream))
    monkeypatch.setattr(speech, "_recognize", AsyncMock(return_value="[00:00:00] 私人原文"))
    monkeypatch.setattr(speech, "_download", AsyncMock(side_effect=AssertionError("network download")))
    monkeypatch.setattr(video_cache, "matching", Mock(side_effect=AssertionError("shared cache lookup")))
    monkeypatch.setattr(video_cache, "publish", Mock(side_effect=AssertionError("shared cache publication")))


def test_direct_generation_is_private_reuses_account_source_without_original(clients, monkeypatch):
    alice, bob, _ = clients
    link = "https://cdn.example.org/directory/lesson.wav"

    async def download(url, destination, *, on_progress):
        assert url == link
        destination.write_bytes(audio())
        await on_progress(len(audio()), len(audio()))

    monkeypatch.setattr(media_http, "download_direct", download)
    result = alice.post(MEDIA + "/direct", headers=ALICE, json={"url": link})
    assert result.status_code == 201, result.text
    url = result.json()["url"]
    parameters = {**PRESET, "url": url}
    preview = alice.post(TASKS + "/preview", headers=ALICE, json=parameters).json()
    assert preview["cache"] == "none" and preview["notes"] == [] and preview["duration"] == 5
    assert bob.post(TASKS + "/preview", headers=BOB, json=parameters).status_code == 422
    assert bob.post(TASKS + "/generate", headers=BOB, json=parameters).status_code == 409
    assert bob.get(TASKS).json() == []
    assert alice.post(TASKS + "/generate", headers=ALICE, json={**parameters, "cache_mode": "only"}).status_code == 409
    path = submit(alice, url)
    task = finished(alice, path)
    assert task["status"] == "completed", task
    assert not any(local_media._root().iterdir())
    assert [item["stage"] for item in task["stages"]] == ["resolve", "split", "transcribe", "write", "save"]
    assert task["completed_asr"] == 1 and task["asr_model"]
    assert not speech._recognize.await_args.args[1].path.parent.exists()
    note_path = "/api/notes/" + task["note_id"]
    note = alice.get(note_path).json()
    assert note["title"] == "课程总结" and note["content"] == "个人学习笔记"
    assert bob.get(note_path).status_code == 404
    assert bob.get(note_path + "/source", headers=BOB).status_code == 404
    source = alice.get(note_path + "/source", headers=ALICE).json()
    assert source["kind"] == "asr" and source["transcript"] == "[00:00:00] 私人原文"
    generated = finished(alice, submit(alice, url, source_note_id=task["note_id"]))
    assert generated["status"] == "completed" and generated["note_id"] != task["note_id"]
    speech._recognize.assert_awaited_once()
    speech._download.assert_not_awaited()
    video_cache.matching.assert_not_called()
    video_cache.publish.assert_not_called()
    assert all(call.kwargs["text"] == "私人原文" for call in bailian.stream.call_args_list)
    with closing(connect()) as db:
        dump = "\n".join(db.iterdump())
    assert link not in dump and str(local_media._root()) not in dump


def test_embedded_subtitle_clip_bypasses_asr_and_keeps_original_time(clients, tmp_path):
    alice = clients[0]
    output = tmp_path / "lesson.mkv"
    subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error",
         "-f", "lavfi", "-i", "anullsrc=d=5", "-f", "srt", "-i", "pipe:0", "-c:s", "srt", str(output)],
        input=("1\n00:00:00,000 --> 00:00:01,000\n开场\n\n"
               "2\n00:00:02,000 --> 00:00:03,000\n重点\n").encode(),
        check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    uploaded = alice.post(MEDIA, headers={**ALICE, "X-File-Name": output.name}, content=output.read_bytes()).json()
    assert uploaded["has_audio"] and uploaded["has_subtitles"]
    url = uploaded["url"]
    ranges = [[2, 4]]
    choices = alice.post(TASKS + "/tracks", headers=ALICE, json={"url": url, "ranges": ranges}).json()
    [track] = choices["tracks"]
    assert track["sample"] == "[00:00:02] 重点"
    task = finished(alice, submit(alice, url, ranges=ranges, source_mode=track["id"]))
    assert task["status"] == "completed", task
    source = alice.get("/api/notes/" + task["note_id"] + "/source", headers=ALICE).json()
    assert source["kind"] == "captions" and source["transcript"] == track["sample"]
    assert bailian.stream.call_args.kwargs["text"] == "重点"
    speech._recognize.assert_not_awaited()
    assert not any(local_media._root().iterdir())
    assert output.is_file()


def test_paused_local_split_requires_identical_upload_and_skips_finished_audio(clients):
    alice, bob, _ = clients
    waiting = Event()
    calls = []

    async def recognize(transport, segment, key, precise, model):
        assert segment.path.is_file() and segment.path.parent != local_media._root()
        calls.append(segment.start_ms)
        if len(calls) == 2:
            waiting.set()
            await asyncio.Future()
        return f"[00:00:0{segment.start_ms // 1000}] 片段"

    speech._recognize.side_effect = recognize
    url = stage(alice)
    path = submit(alice, url, ranges=[[0, 1], [2, 4]])
    assert waiting.wait(8)
    assert bob.post(path + "/pause", headers=BOB).status_code == 404
    assert alice.request("DELETE", MEDIA, headers=ALICE, json={"url": url}).status_code == 204
    assert len(list(local_media._root().iterdir())) == 1
    paused = alice.post(path + "/pause", headers=ALICE).json()
    assert paused["status"] == "paused" and paused["resumable"] and paused["needs_file"]
    assert paused["completed_asr"] == 1 and paused["stages"][-1]["total"] == 2
    assert not any(local_media._root().iterdir())
    assert alice.get("/api/notes").json() == []
    assert alice.post(path + "/resume", headers=ALICE).status_code == 409
    different = stage(alice, seconds=2)
    assert different != url and alice.post(path + "/resume", headers=ALICE).status_code == 409
    assert alice.request("DELETE", MEDIA, headers=ALICE, json={"url": different}).status_code == 204
    assert stage(alice) == url
    assert alice.post(path + "/resume", headers=ALICE).status_code == 202
    done = finished(alice, path)
    assert done["status"] == "completed" and done["completed_asr"] == 2
    assert calls == [0, 2000, 2000]
    assert alice.get("/api/ai/status").json()["calls"] == 1
    assert not any(local_media._root().iterdir())


def test_generation_failure_keeps_source_and_resumes_without_reupload(clients):
    alice = clients[0]
    stream = bailian.stream.side_effect
    bailian.stream.side_effect = bailian.GenerationError("可用额度不足。")
    path = submit(alice, stage(alice))
    failed = finished(alice, path)
    assert failed["status"] == "failed" and failed["resumable"] and not failed.get("needs_file")
    assert failed["error_code"] == "quota"
    assert not any(local_media._root().iterdir())
    assert alice.get("/api/notes").json() == []
    bailian.stream.side_effect = stream
    assert alice.post(path + "/resume", headers=ALICE).status_code == 202
    assert finished(alice, path)["status"] == "completed"
    speech._recognize.assert_awaited_once()
    assert alice.get("/api/ai/status").json()["calls"] == 1
