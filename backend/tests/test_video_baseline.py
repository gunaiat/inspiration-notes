"""M0 video replay. Exercise ingestion through persistence, not a model's writing quality.

The inputs are original synthetic lessons. Audio is silence with mocked ASR responses.
The writer copies its actual input, without access to the expected facts.
"""

from collections import Counter
import json
from pathlib import Path
import subprocess
from time import monotonic, sleep

import httpx
import imageio_ffmpeg
import pytest

from app import bailian, speech, tasks, video_jobs

CASES = json.loads((Path(__file__).parent / "fixtures/video_baseline.json").read_text(encoding="utf8"))
ALICE = {"X-Expected-Account": "alice@example.com"}
BVID = "BVm0Test0001"
SUB = "https://aisubtitle.hdslb.com/bfs/subtitle/mock"
AUDIO = "https://cdn.bilivideo.com/mock.m4s"


def test_video_baseline_inventory():
    assert len({case["id"] for case in CASES}) == 20
    assert Counter(case["kind"] for case in CASES) == {
        "captions": 6, "asr": 4, "long": 4, "tutorial": 3, "failure": 3,
    }


def _silence(duration):
    # Run the real downloader, FFmpeg splitter and timeline conversion without storing binary fixtures.
    return subprocess.check_output([
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "lavfi",
        "-i", "anullsrc=r=16000:cl=mono", "-t", str(duration), "-c:a", "aac",
        "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1",
    ], timeout=10)


def _offline_video(case, cues, requests):
    part, duration = case.get("part", 1), case.get("duration", 120)
    pages = [{"cid": p, "duration": duration} for p in range(1, part + 1)]
    view = {"bvid": BVID, "title": case["title"], "pages": pages, "rights": case.get("rights", {})}
    tracks = [] if case["kind"] == "asr" or not cues else [
        {"lan": case.get("language", "zh-CN"), "subtitle_url": SUB},
    ]

    def respond(request):
        url = str(request.url)
        requests.append(url)
        if request.url.path == "/x/web-interface/view":
            data = view
        elif request.url.path == "/x/player/v2":
            assert request.url.params["cid"] == str(part)
            data = {"subtitle": {"subtitles": tracks}}
        elif url == SUB:
            return httpx.Response(200, json={"body": [{"from": t, "content": s} for t, s in cues]})
        elif request.url.path == "/x/player/playurl":
            assert request.url.params["cid"] == str(part)
            data = {"dash": {"audio": [{"baseUrl": AUDIO}]}}
        elif url == AUDIO:
            return httpx.Response(200, content=_silence(duration))
        elif url == speech._TIMED_URL:
            offset = (requests.count(url) - 1) * 180
            sentences = [
                {"begin_time": (t - offset) * 1000, "end_time": (t - offset) * 1000 + 500,
                 "sentence_end": True, "text": s}
                for t, s in cues if offset <= t < offset + 180
            ]
            return httpx.Response(200, json={"output": {"sentences": sentences}})
        else:
            raise AssertionError(url)
        return httpx.Response(200, json={"code": 0, "data": data})

    return httpx.MockTransport(respond)


def _finish(client, task_id):
    deadline = monotonic() + 12
    while monotonic() < deadline:
        task = client.get("/api/tasks/" + task_id).json()
        if task["status"] not in tasks.ACTIVE and task_id not in video_jobs._jobs:
            return task
        sleep(0.02)
    pytest.fail("Video job did not finish")


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_video_replay(case, clients, monkeypatch):
    alice, bob, _ = clients
    requests, inputs = [], []
    cues = case["cues"]
    if case["kind"] == "long":
        # Generate timestamped practice lines between labelled facts, exceeding the 12k window.
        cues = sorted(cues + [[t, f"Exercise {t} {case['exercise']}"] for t in range(5, case["duration"], 8)])

    async def stream(*, text, **kwargs):
        inputs.append(text)
        if text.startswith("## "):  # The final call only summarizes the chapter drafts.
            yield {"type": "delta", "text": "# 全片\n## 摘要\n详见下文。"}
        else:
            lines = [line for line in text.splitlines() if not line.startswith("Exercise ")]
            yield {"type": "delta", "text": f"# 记录 {len(inputs)}\n## 对比 [00:00:01]\n"}
            yield {"type": "delta", "text": "\n".join(lines) or "课堂练习"}
        if case.get("failure") != "interrupted":
            yield {"type": "done", "usage": {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10}}

    monkeypatch.setenv("DASHSCOPE_API_KEY", "offline-test-only")
    monkeypatch.setenv("INSPIRATION_AI_MODEL", "baseline-writer")
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: _offline_video(case, cues, requests))
    monkeypatch.setattr(bailian, "stream", stream)
    url = f"https://www.bilibili.com/video/{BVID}/" + (f"?p={case['part']}" if "part" in case else "")
    payload = {
        "url": url, "template_id": "detailed", "note_type": "详细笔记", "template": "按讲述顺序整理事实。",
        "prompt_version": 3, "glossary": case.get("glossary", ""), "ranges": case.get("ranges", []),
        "allow_asr": case.get("failure") != "no_consent",
    }
    response = alice.post("/api/tasks/generate", headers=ALICE, json=payload)
    assert response.status_code == 202, response.text
    task = _finish(alice, response.json()["id"])
    usage = alice.get("/api/ai/status").json()
    assert usage["calls"] == case.get("charges", 1)
    assert requests.count(AUDIO) == int(case["kind"] == "asr")
    if case["kind"] == "failure":
        assert task["status"] == "failed" and case["error"] in task["message"]
        assert "note_id" not in task and alice.get("/api/notes").json() == []
        assert len(inputs) == case["charges"] and usage["metered_calls"] == 0
        return

    assert task["status"] == "completed", task
    path = "/api/notes/" + task["note_id"]
    source = alice.get(path + "/source", headers=ALICE).json()
    note = alice.get(path).json()
    assert source["url"] == task["url"] == url and source["title"].startswith(case["title"])
    assert note["model"] == task["model"] == "baseline-writer"
    assert bob.get(path).status_code == 404
    assert usage["metered_calls"] == 1 and usage["total_tokens"] == task["total_tokens"] == len(inputs) * 10
    if case["kind"] == "asr":
        assert source["kind"] == "asr" and source["precise"]
        assert requests.count(speech._TIMED_URL) == task["completed_asr"] == 1 + cues[-1][0] // 180
    else:
        assert source["kind"] == "captions" and SUB in requests and speech._TIMED_URL not in requests
    if case["kind"] == "long":
        assert len(inputs) - 1 == task["completed_chapters"] >= 2
        assert "merge" in {item["stage"] for item in task["stages"]}
        assert "## 摘要" in note["content"]
        inputs.pop()  # Compare the individual, unabridged chapter inputs.
    else:
        assert len(inputs) == 1

    # Exact cue order, timing, half-open selection and glossary application are all observable.
    selected = [(t, s) for t, s in cues if not payload["ranges"] or any(a <= t < b for a, b in payload["ranges"])]
    expected = "\n".join(f"[{t // 3600:02}:{t // 60 % 60:02}:{t % 60:02}] {s}" for t, s in selected)
    for rule in payload["glossary"].splitlines():
        expected = expected.replace(*rule.split("="))
    assert source["transcript"] == expected
    assert "".join(inputs) == "\n".join(line[11:] for line in expected.splitlines())
    body = note["content"]
    assert body.startswith(f"视频来源：<{url}>\n") and "[00:00:01]" not in body
    assert case.get("markdown", "") in body
    assert not any(omitted in body for omitted in case.get("exclude", []))
    positions = [body.index(fact) for fact in case["facts"]]
    assert positions == sorted(positions)
