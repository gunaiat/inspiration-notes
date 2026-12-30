"""Offline preflight tests. Never contact a platform, download media, or call a model."""

from collections import deque
from contextlib import closing
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app import bilibili, local_media, media_http, platform_extractor, platforms, speech, subtitle_quality, video_preview
from app.database import connect

INSPECT = "/api/tasks/inspect"
ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}
LINK = "https://www.bilibili.com/video/BV1xx411c7mD/"
VIEW = {"bvid": "BV1xx411c7mD", "cid": 42, "duration": 300, "title": "示例"}
PLAYER = {"subtitle": {"subtitles": [{"lan": "zh", "subtitle_url": "//aisubtitle.hdslb.com/test?sig=private"}]}}
PLAY = {"dash": {"audio": [{"baseUrl": "https://cdn.bilivideo.cn/audio.m4s?sig=private"}]}}
YOUTUBE = "https://www.youtube.com/watch?v=12345_678-A"
PUBLIC = {"id": "12345_678-A", "duration": 300, "title": "示例"}


def test_check_and_repair_respect_original_timeline_and_disjoint_selection():
    ranges = ((0, 200), (300, 380))
    text = (
        "[00:02:00] 结尾\n[00:00:50] 这是重复的字幕\n[00:00:50] 这是重复的字幕\n"
        "[00:00:51] 这是重复的字幕\n[00:03:20] 选区外\n[00:05:10] 下一课\n"
        "[00:06:20] 超出时长\n[00:61:00] 时间异常"
    )
    info = subtitle_quality.analyze(text, 380, ranges)
    assert info == {
        "count": 3, "duplicates": 2, "out_of_bounds": 2, "out_of_order": 1,
        "sparse": True, "last_second": 310,
        "gaps": [
            {"kind": "head", "start": 0, "end": 48},
            {"kind": "middle", "start": 55, "end": 118},
            {"kind": "tail", "start": 125, "end": 200},
            {"kind": "tail", "start": 315, "end": 380},
        ],
    }
    cleaned = subtitle_quality.clean(text, 380, ranges)
    assert subtitle_quality.analyze(cleaned, 380, ranges)["gaps"] == info["gaps"]
    extra = "[00:01:03] 补录\n[00:01:03] 补录\n[00:04:00] 选区外\n[00:02:00] 结尾"
    assert subtitle_quality.combine(cleaned, extra, 380, ranges) == (
        "[00:00:50] 这是重复的字幕\n[00:01:03] 补录\n[00:02:00] 结尾\n[00:05:10] 下一课"
    )


def test_minimum_gap_applies_after_both_guards_but_tail_reaches_interval_end():
    text = "[00:00:46] 开头\n[00:01:38] 结尾"
    # The 44-second head is too short after guarding the following cue.
    assert subtitle_quality.analyze(text, 148)["gaps"] == [
        {"kind": "middle", "start": 51, "end": 96},
        {"kind": "tail", "start": 103, "end": 148},
    ]


def test_no_short_pauses_or_missing_selection_in_suggestions_keep_intentional_repetitions():
    text = "[00:00:05] 好\n[00:00:06] 好\n[00:01:40] 练习\n[00:01:43] 练习"
    info = subtitle_quality.analyze(text, 130, ((0, 10), (100, 130)))
    assert info["gaps"] == [] and not info["sparse"] and info["duplicates"] == 0
    paragraph = "段落" * 80
    long = f"[00:00:05] {paragraph}\n[00:00:06] {paragraph}"
    assert subtitle_quality.clean(long, 10) == long
    assert subtitle_quality.clean("[00:00:10] 结尾", 10) == ""
    with pytest.raises(bilibili.VideoError, match="上限"):
        subtitle_quality.combine("[00:00:00] " + "甲" * 120000, "[00:00:02] " + "乙" * 120000, 4)


def test_suggests_only_the_ten_longest_disjoint_gaps_in_playback_order():
    text = "\n".join(f"[00:{i:02d}:00] 要点 {i}" for i in range(13))
    gaps = subtitle_quality.analyze(text, 900)["gaps"]
    assert len(gaps) == 10 and gaps[-1] == {"start": 725, "end": 900, "kind": "tail"}
    assert all(a["end"] <= b["start"] for a, b in zip(gaps, gaps[1:]))


@pytest.fixture
def bili(monkeypatch):
    calls = []
    replies = deque()

    def respond(request):
        assert request.url.host in {"api.bilibili.com", "aisubtitle.hdslb.com"}
        calls.append(request.url.path)
        response = replies.popleft()
        if isinstance(response, Exception):
            raise response
        if request.url.host == "api.bilibili.com" and "code" not in response:
            response = {"code": 0, "data": response}
        return httpx.Response(200, json=response)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(respond))
    yield calls, replies
    assert not replies


def test_bili_read_entire_track_but_return_short_preview_only_no_signed_media(clients, bili, monkeypatch):
    alice = clients[0]
    calls, replies = bili
    monkeypatch.setattr(speech, "transcribe", AsyncMock(side_effect=AssertionError))
    cues = [{"from": i, "content": str(i)} for i in range(6)] + [
        {"from": 120, "content": "超出节选"}, {"from": 4, "content": "4"},
        {"from": 300, "content": "越界"}, {"from": -1, "content": "异常"},
    ]
    replies.extend([VIEW, PLAYER, {"body": cues}, PLAY])
    response = alice.post(INSPECT, json={"url": LINK}, headers=ALICE)
    assert response.status_code == 200, response.text
    report = response.json()
    assert "private" not in response.text and "超出节选" not in response.text
    assert report["audio"] == "available" and report["status"] == "captions" and not report["error"]
    track, = report["tracks"]
    assert len(track["sample"].splitlines()) == 6
    info = report["quality"][track["id"]]
    assert info["count"] == 7 and info["last_second"] == 120
    assert info["out_of_bounds"] == 2 and info["out_of_order"] == info["duplicates"] == 1
    assert calls == ["/x/web-interface/view", "/x/player/v2", "/test", "/x/player/playurl"]
    speech.transcribe.assert_not_called()
    assert alice.get("/api/tasks").json() == []


def test_batch_probe_only_checks_preferred_captions_and_skips_saved_text(clients, bili, monkeypatch):
    calls, replies = bili
    saved = Mock(side_effect=AssertionError("batch checks must not load private transcripts"))
    monkeypatch.setattr(video_preview, "_saved_tracks", saved)
    player = {"subtitle": {"subtitles": [
        {"lan": "en", "subtitle_url": "//aisubtitle.hdslb.com/other"},
        *PLAYER["subtitle"]["subtitles"],
    ]}}
    replies.extend([VIEW, player, {"body": [{"from": 0, "content": "首选字幕"}]}])
    data = {"url": LINK, "preferred_only": True}
    for _ in range(2):
        response = clients[0].post(INSPECT, headers=ALICE, json=data)
        report = response.json()
        assert report["status"] == "captions" and report["saved"] == []
        assert len(report["tracks"]) == 1 and "private" not in response.text
    assert calls == ["/x/web-interface/view", "/x/player/v2", "/test"]
    saved.assert_not_called()
    assert clients[0].post(INSPECT, headers=ALICE, json={**data, "refresh": "yes"}).status_code == 422


def test_inspection_cache_scopes_public_results_and_rereads_saved_notes(clients, monkeypatch):
    alice, bob, _ = clients
    clock = Mock(return_value=100)
    probe = AsyncMock(return_value=bilibili.Inspection(audio="available"))
    saved = Mock(return_value=[{"sample": "刚刚保存的内容"}])
    monkeypatch.setattr(video_preview, "monotonic", clock)
    monkeypatch.setattr(video_preview, "_saved_tracks", saved)
    monkeypatch.setattr(platforms, "inspect_sources", probe)

    def inspect(client=alice, headers=ALICE, **options):
        response = client.post(INSPECT, headers=headers, json={"url": LINK, **options})
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        return response.json()

    assert inspect()["saved"] == saved.return_value
    saved.return_value = []
    assert inspect()["saved"] == [] and probe.await_count == 1
    inspect(ranges=[[5, 105]])
    inspect(preferred_only=True)
    inspect(bob, BOB)
    assert probe.await_count == 4
    clock.return_value = 161
    inspect()
    assert probe.await_count == 5
    probe.side_effect = [bilibili.AccessRestricted("受限"), bilibili.ConnectionFailure("超时"),
                         bilibili.Inspection(audio="unavailable"), bilibili.Inspection(audio="available")]
    assert inspect(refresh=True)["status"] == "restricted"
    assert inspect()["status"] == "unknown"
    assert inspect()["status"] == "unavailable"
    assert inspect()["status"] == inspect()["status"] == "audio"
    assert probe.await_count == 9


@pytest.mark.parametrize("replies,status,audio", [
    ([VIEW, {}, PLAY], "audio", "available"),
    ([VIEW, {}, {}], "unavailable", "unavailable"),
    ([VIEW, {"subtitle": {"need_login_subtitle": True}}, {}], "restricted", "unavailable"),
    ([VIEW, PLAYER, {"body": [{"from": 10, "content": "字幕"}]}, httpx.ReadTimeout("private")],
     "captions", "unknown"),
    ([{"code": -412, "message": "private"}], "restricted", "unknown"),
    ([VIEW, PLAYER, httpx.ReadTimeout("private")], "unknown", "unknown"),
])
def test_bili_distinguishes_usable_tracks_from_restrictions_and_outages(clients, bili, replies, status, audio):
    bili[1].extend(replies)
    response = clients[0].post(INSPECT, json={"url": LINK}, headers=ALICE)
    assert "private" not in response.text
    report = response.json()
    assert report["status"] == status and report["audio"] == audio
    assert bool(report["error"]) == (status not in ("captions", "audio"))


def test_public_platform_inspects_each_track_without_media_and_respects_ranges(clients, monkeypatch):
    extract = AsyncMock(return_value={
        **PUBLIC, "automatic_captions": {"zh": [{"ext": "srt", "url": "https://www.youtube.com/track?sig=private"}]},
        "formats": [{"url": "https://cdn.googlevideo.com/audio?sig=private", "ext": "m4a"}],
    })
    raw = ("1\n00:00:01,000 --> 00:00:05,000\n开场\n\n2\n00:01:00,000 --> 00:01:05,000\n重点\n\n"
           "3\n00:02:00,000 --> 00:02:01,000\n区间外\n")
    read = AsyncMock(return_value=(raw.encode(), "text/plain"))
    monkeypatch.setattr(platform_extractor, "extract", extract)
    monkeypatch.setattr(media_http, "read", read)
    response = clients[0].post(INSPECT, json={"url": YOUTUBE, "ranges": [[55, 120]]}, headers=ALICE)
    report = response.json()
    assert "private" not in response.text and report["status"] == "captions" and report["audio"] == "available"
    track, = report["tracks"]
    assert track["automatic"] and track["sample"] == "[00:01:00] 重点"
    assert report["quality"][track["id"]]["gaps"] == [{"start": 65, "end": 120, "kind": "tail"}]
    assert read.await_count == extract.await_count == 1


def test_title_only_not_identified_as_readable_and_restriction_is_separate(clients, monkeypatch):
    extract = AsyncMock(side_effect=[PUBLIC, {**PUBLIC, "availability": "needs_auth"}, bilibili.ConnectionFailure("超时")])
    monkeypatch.setattr(platform_extractor, "extract", extract)
    for status in ["unavailable", "restricted", "unknown"]:
        report = clients[0].post(INSPECT, json={"url": YOUTUBE}, headers=ALICE).json()
        assert report["status"] == status and report["error"] and not report["tracks"]


def test_local_inspection_requires_matching_account_and_reports_invalid_embedded_times(clients, monkeypatch, tmp_path):
    alice, bob, guest = clients
    url = "local-media://" + "1" * 64
    data = {"url": url}
    for client, headers, status in (
        (guest, ALICE, 401), (bob, ALICE, 409), (alice, {}, 422),
        (alice, {**ALICE, "Origin": "https://attacker.example"}, 403),
    ):
        assert client.post(INSPECT, headers=headers, json=data).status_code == status
    assert alice.post(INSPECT, headers=ALICE, json={"url": "https://127.0.0.1/private"}).status_code == 422
    raw = ("1\n00:00:02,000 --> 00:00:03,000\n重点\n\n2\n00:03:00,000 --> 00:03:01,000\n越界\n")
    monkeypatch.setattr(local_media, "_ffmpeg", AsyncMock(return_value=raw))
    file = tmp_path / "private.mkv"
    file.touch()
    with closing(connect()) as db:
        owner = db.execute("SELECT id FROM auth_users WHERE email='alice@example.com'").fetchone()[0]
    item = local_media._Media(owner, file, "private", 1, 100, False, (local_media._Track(1, "中文"),), float("inf"))
    monkeypatch.setitem(local_media._files, url, item)
    report = alice.post(INSPECT, headers=ALICE, json=data).json()
    assert report["status"] == "captions" and report["audio"] == "unavailable"
    track, = report["tracks"]
    assert report["quality"][track["id"]]["out_of_bounds"] == 1
    monkeypatch.delitem(local_media._files, url)
    assert not alice.post(INSPECT, headers=ALICE, json=data).json()["tracks"]
    monkeypatch.setitem(local_media._files, url, item)
    other = bob.post(INSPECT, headers=BOB, json=data)
    assert "private" not in other.text and "重点" not in other.text and not other.json()["tracks"]
