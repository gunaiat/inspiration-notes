"""Offline tests for public Bilibili metadata, captions and DASH selection."""

import asyncio
from collections import deque

import httpx
import pytest

from app import bilibili, platforms


BVID = "BV1xx411c7mD"
URL = f"https://www.bilibili.com/video/{BVID}/"
SHORT = "https://b23.tv/ab3Cde"
SUB = "//aisubtitle.hdslb.com/bfs/subtitle/track?sign=private"
AUDIO = "https://upos-sz-mirrorhw.bilivideo.com/audio.m4s?sign=private"
VIEW = {"bvid": BVID, "aid": 2, "title": "公开课", "cid": 42, "duration": 61}


@pytest.fixture
def exchange(monkeypatch):
    requests = []
    responses = deque()

    def respond(request):
        requests.append(request)
        assert request.method == "GET" and request.url.scheme == "https"
        assert "authorization" not in request.headers and "cookie" not in request.headers
        assert request.headers["referer"] == "https://www.bilibili.com/"
        assert all(0 < seconds < 60 for seconds in request.extensions["timeout"].values())
        reply = responses.popleft()
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    def transport(*, trust_env):
        assert trust_env is False
        return httpx.MockTransport(respond)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    yield requests, responses
    assert not responses


def ok(data):
    return {"code": 0, "data": data}


def player(*tracks):
    return ok({"subtitle": {"subtitles": [{"lan": lan, "subtitle_url": url} for lan, url in tracks]}})


@pytest.mark.parametrize(("url", "expected"), [
    (f"  http://m.bilibili.com/video/{BVID}?share=abc&p=3#t=10 ", URL + "?p=3"),
    ("https://bilibili.com/video/av2", "https://www.bilibili.com/video/av2/"),
    (SHORT + "/?from=abc&p=2", SHORT + "?p=2"),
])
def test_validate_url(url, expected):
    assert bilibili.validate_url(url) == expected


@pytest.mark.parametrize("url", [
    "file://www.bilibili.com/video/av1", "http://localhost/video/av2",
    "https://www.bilibili.com.example.org/video/av2", "https://evil@b23.tv/ab3Cde",
    "https://b23.tv:443/abc", "https://b23.tv/abc/other", "https://b23.tv/%2E%2E",
    "https://www.bilibili.com\\@evil/video/av2", "https://www.bilibili.com/video/av0",
    "https://www.bilibili.com/video/BVshort", URL + "more", URL + "\n?q=xyz",
    URL + "?p=2&p=1", URL + "?p=0", URL + "?p=abc", URL + "?p=-1",
])
def test_bad_links_never_reach_network(exchange, url):
    with pytest.raises(ValueError):
        bilibili.validate_url(url)
    with pytest.raises(bilibili.VideoError):
        asyncio.run(bilibili.resolve(url))
    assert exchange[0] == []


@pytest.mark.parametrize("target", [
    "http://127.0.0.1/video/av2", "https://evil.org", SHORT, "//www.bilibili.com/video/av2",
    "https://www.bilibili.com@evil.org/video/av2", "https://www.bilibili.com/redirect",
])
def test_short_redirect_is_checked_before_any_further_request(exchange, target):
    requests, replies = exchange
    replies.append(httpx.Response(302, headers={"location": target}))
    with pytest.raises(bilibili.VideoError, match="短链接"):
        asyncio.run(bilibili.resolve(SHORT + "?share=private"))
    assert [str(request.url) for request in requests] == [SHORT]


def test_short_link_av_and_part_use_manual_chinese_captions_without_audio(exchange):
    requests, replies = exchange
    replies.extend([
        httpx.Response(302, headers={"location": "http://m.bilibili.com/video/av2?p=2&share=private"}),
        ok({**VIEW, "duration": 9000, "pages": [
            {"page": 1, "cid": 42, "duration": 8000}, {"page": 2, "cid": 43, "duration": 3700, "part": "概论"},
        ]}),
        player(("en", SUB + "english"), ("ai-zh", SUB + "auto"), ("zh-CN", SUB)),
        {"body": [{"from": 0.2, "content": "  开场\n白  "}, {"from": 1, "content": " "},
                  {"from": 3671.99, "content": "结束"}]},
    ])
    result = asyncio.run(bilibili.resolve(SHORT))
    assert result == bilibili.Video("公开课 · P2 概论", URL + "?p=2", 3700, "[00:00:00] 开场 白\n[01:01:11] 结束")
    assert [str(request.url) for request in requests] == [
        SHORT, "https://api.bilibili.com/x/web-interface/view?aid=2",
        f"https://api.bilibili.com/x/player/v2?bvid={BVID}&cid=43", "https:" + SUB,
    ]


def test_unavailable_caption_tries_other_public_track(exchange):
    requests, replies = exchange
    replies.extend([
        ok(VIEW),
        player(("zh-CN", SUB), ("ai-zh", SUB + "auto"), ("zh", "//evil.example/track")),
        httpx.Response(403), {"body": [{"from": 60, "content": "自动字幕"}]},
    ])
    video = asyncio.run(bilibili.resolve(URL))
    assert video.transcript == "[00:01:00] 自动字幕"
    assert str(requests[-1].url) == "https:" + SUB + "auto"


@pytest.mark.parametrize("inspect", [True, False])
def test_network_error_on_preferred_caption_uses_next_track_for_inspection_and_generation(exchange, inspect):
    requests, replies = exchange
    replies.extend([
        ok(VIEW), player(("zh", SUB), ("en", SUB + "en")),
        httpx.ReadTimeout("private"), {"body": [{"from": 3, "content": "Backup"}]},
    ])
    if inspect:
        replies.append(ok({}))
        track, = asyncio.run(bilibili.inspect_sources(URL)).tracks
        assert track.sample == "[00:00:03] Backup"
    else:
        video = asyncio.run(bilibili.resolve(URL))
        assert video.transcript == "[00:00:03] Backup" and not video.audio_url
    assert str(requests[3].url) == "https:" + SUB + "en"


def test_network_failure_with_no_readable_alternative_never_starts_asr(exchange):
    requests, replies = exchange
    replies.extend([ok(VIEW), player(("zh", SUB), ("en", SUB + "en")),
                    httpx.ReadError("private"), {"body": []}])
    with pytest.raises(bilibili.ConnectionFailure, match="网络") as exc:
        asyncio.run(bilibili.resolve(URL))
    assert "private" not in str(exc.value)
    assert len(requests) == 4 and not any(r.url.path.endswith("/playurl") for r in requests)


def test_network_failure_for_specific_track_never_substitutes_another_language(exchange):
    requests, replies = exchange
    listing = player(("zh", SUB), ("en", SUB + "en"))
    raw = {"body": [{"from": 1, "content": "内容"}]}
    replies.extend([ok(VIEW), listing, raw, raw])
    selected, _ = asyncio.run(bilibili.caption_tracks(URL))
    replies.extend([ok(VIEW), listing, httpx.ReadTimeout("private")])
    with pytest.raises(bilibili.ConnectionFailure, match="超时"):
        asyncio.run(bilibili.resolve(URL, source=selected.id))
    assert len(requests) == 7 and str(requests[-1].url) == "https:" + SUB


def test_batch_inspection_reads_only_preferred_caption_and_skips_dash_when_readable(exchange):
    requests, replies = exchange
    replies.extend([ok(VIEW), player(("en", SUB + "en"), ("zh", SUB)),
                    {"body": [{"from": n, "content": str(n)} for n in range(10)]}])
    report = asyncio.run(platforms.inspect_sources(URL, preferred_only=True))
    track, = report.tracks
    assert track.language == "zh" and report.quality[track.id]["count"] == 10
    assert len(track.sample.splitlines()) == 6 and report.audio == "unknown"
    assert len(requests) == 3 and str(requests[-1].url) == "https:" + SUB


def test_batch_inspection_does_not_rule_out_unchecked_tracks(exchange):
    requests, replies = exchange
    replies.extend([ok(VIEW), player(("zh", SUB), ("en", SUB + "en")),
                    httpx.Response(403), ok({})])
    report = asyncio.run(bilibili.inspect_sources(URL, preferred_only=True))
    assert len(requests) == 4 and requests[-1].url.path.endswith("/playurl")
    assert not report.tracks and report.audio == "unknown"
    assert "尚未检测" in str(report.failure) and not isinstance(report.failure, bilibili.AccessRestricted)


def test_view_captions_only_belong_to_default_part(exchange):
    view = ok({
        **VIEW, "subtitle": {"list": [{"lan": "zh-CN", "subtitle_url": SUB}]},
        "pages": [{"cid": 42, "duration": 61}, {"cid": 43, "duration": 61}],
    })
    replies = exchange[1]
    replies.extend([view, player(), {"body": [{"from": 1, "content": "第一页"}]}])
    assert asyncio.run(bilibili.resolve(URL)).transcript == "[00:00:01] 第一页"
    replies.extend([view, player(), ok({"dash": {"audio": [{"baseUrl": AUDIO}]}})])
    assert asyncio.run(bilibili.resolve(URL + "?p=2")).audio_url == AUDIO


@pytest.mark.parametrize("subtitle", [
    player(), player(("zh", "https://aisubtitle.hdslb.com.evil.test/data")),
    ok({"subtitle": {"need_login_subtitle": True, "subtitles": [{"subtitle_url": SUB}]}}),
    {"code": -101, "message": "sign in"},
])
def test_public_audio_fallback_prefers_low_bitrate_and_allows_safe_backup(exchange, subtitle):
    requests, replies = exchange
    replies.extend([
        ok(VIEW), subtitle, ok({"dash": {"audio": [
            {"baseUrl": AUDIO + "high", "bandwidth": 132000},
            {"baseUrl": AUDIO + "other", "codecs": "ec-3", "bandwidth": 32000},
            {"base_url": "https://unsafe.example/media", "backup_url": [AUDIO], "bandwidth": 64000},
        ]}}),
    ])
    video = asyncio.run(bilibili.resolve(URL + "?token=private"))
    assert video == bilibili.Video("公开课", URL, 61, audio_url=AUDIO)
    assert "private" not in repr(video)
    assert [r.url.path for r in requests] == ["/x/web-interface/view", "/x/player/v2", "/x/player/playurl"]
    assert dict(requests[-1].url.params) == {"bvid": BVID, "cid": "42", "qn": "16", "fnval": "16"}


@pytest.mark.parametrize("url", [
    "https://127.0.0.1/a", "http://cdn.bilivideo.com/a", "https://user@cdn.bilivideo.cn/abc",
    "https://cdn.bilivideo.cn:8080/a", "https://cdn.bilivideo.com.evil/a",
    "https://cdn.bilivideo.com@evil/a", "https://evil\\@cdn.bilivideo.com/a",
])
def test_unsafe_audio_urls_are_not_returned(exchange, url):
    assert not bilibili.is_audio_url(url)
    assert bilibili.is_audio_url("https://cdn.bilivideo.cn:443/audio")
    exchange[1].extend([ok(VIEW), player(), ok({"dash": {"audio": [{"baseUrl": url}]}})])
    with pytest.raises(bilibili.VideoError, match="音频"):
        asyncio.run(bilibili.resolve(URL))


@pytest.mark.parametrize(("url", "reply", "message"), [
    (URL + "?p=3", ok(VIEW), "分 P"),
    (URL, ok({**VIEW, "duration": 7201}), "2 小时"),
    (URL, ok({**VIEW, "rights": {"pay": 1}}), "公开播放"),
    (URL, ok({**VIEW, "bvid": "BV1DACxzEEy1"}), "信息"),
    (URL, {"code": -352, "message": "private"}, "限制"),
    (URL, {"code": -404, "message": "private"}, "不存在"),
    (URL, httpx.Response(200, content=b"private"), "信息"),
    (URL, httpx.Response(200, content=b"x" * (2 * 1024 * 1024 + 1)), "过大"),
    (URL, httpx.Response(412, content=b"private"), "限制"),
    (URL, httpx.ReadTimeout("private"), "超时"),
    (URL, httpx.ReadError("private"), "网络"),
])
def test_metadata_errors_are_sanitized(exchange, url, reply, message):
    exchange[1].append(reply)
    with pytest.raises(bilibili.VideoError, match=message) as exc:
        asyncio.run(bilibili.resolve(url))
    assert "private" not in str(exc.value)


def test_long_caption_limit_includes_timestamps_and_newlines(exchange):
    first = "字" * (240_000 - len("[00:00:00] \n[01:59:59] 末"))
    for suffix in ("末", "末尾"):
        exchange[1].extend([
            ok({**VIEW, "duration": 7200}), player(("zh", SUB)),
            {"body": [{"from": 0, "content": first}, {"from": 7199, "content": suffix}]},
        ])
    assert asyncio.run(bilibili.resolve(URL)).transcript == f"[00:00:00] {first}\n[01:59:59] 末"
    with pytest.raises(bilibili.VideoError, match="240,000"):
        asyncio.run(bilibili.resolve(URL))


def test_does_not_use_preview_audio(exchange):
    exchange[1].extend([ok(VIEW), player(), ok({"timelength": 5000, "dash": {"audio": [{"baseUrl": AUDIO}]}})])
    with pytest.raises(bilibili.VideoError, match="部分音频"):
        asyncio.run(bilibili.resolve(URL))


def test_preview_tracks_and_pick_specific_language_after_url_signature_changes(exchange):
    requests, replies = exchange
    en = "//subtitle.bilibili.com/en?sign=private"
    view = ok({**VIEW, "duration": 18_000})
    tracks = ok({"subtitle": {"subtitles": [
        {"lan": "en", "lan_doc": "English", "subtitle_url": en, "ai_type": 0},
        {"lan": "ai-zh", "lan_doc": "中文", "subtitle_url": SUB},
        {"lan": "unknown", "subtitle_url": "//example.org/other"},
    ]}})
    raw = {"body": [{"from": 8000 + i, "content": f"第 {i} 行"} for i in range(30)]}
    replies.extend([view, tracks, raw, {"body": [{"from": 8105, "content": "Hello"}]}])
    zh_track, en_track = asyncio.run(bilibili.caption_tracks(URL))
    assert zh_track.automatic and zh_track.language == "中文" and len(zh_track.sample.splitlines()) == 6
    assert not en_track.automatic and en_track.language == "English" and en_track.sample == "[02:15:05] Hello"
    assert len(en_track.id) == 16 and en_track.id != zh_track.id
    assert "private" not in repr(vars(en_track)) and len(requests) == 4
    replies.extend([view, player(("en", en + "new"), ("ai-zh", SUB)),
                    {"body": [{"from": 8105, "content": "Hello"}]}])
    video = asyncio.run(bilibili.resolve(URL, source=en_track.id, ranges=((8100, 8200),)))
    assert video.transcript == en_track.sample and str(requests[-1].url) == "https:" + en + "new"
    assert video.duration == 18_000


def test_missing_requested_track_never_falls_back_to_asr_or_a_different_track(exchange):
    requests, replies = exchange
    replies.extend([ok(VIEW), player(("zh", SUB))])
    with pytest.raises(bilibili.VideoError, match="所选字幕"):
        asyncio.run(bilibili.resolve(URL, source="a" * 16))
    assert len(requests) == 2


def test_auto_selection_checks_the_same_public_tracks_as_preview(exchange):
    requests, replies = exchange
    options = player(*[(f"lang{i}", SUB + str(i)) for i in range(4)])
    for _ in range(2):
        replies.extend([ok(VIEW), options, httpx.Response(404), httpx.Response(403), {"body": []},
                        {"body": [{"from": 2, "content": "公开字幕"}]}])
    track, = asyncio.run(bilibili.caption_tracks(URL))
    video = asyncio.run(bilibili.resolve(URL))
    assert track.sample == video.transcript == "[00:00:02] 公开字幕"
    assert not any(r.url.path.endswith("/playurl") for r in requests)


def test_forced_asr_skips_caption_requests_even_for_long_video_with_range(exchange):
    requests, replies = exchange
    replies.extend([ok({**VIEW, "duration": 18_000}), ok({"dash": {"audio": [{"baseUrl": AUDIO}]}})])
    video = asyncio.run(bilibili.resolve(URL, source="asr", ranges=((9000, 9100),)))
    assert video.audio_url == AUDIO and not video.transcript
    assert [req.url.path for req in requests] == ["/x/web-interface/view", "/x/player/playurl"]


def test_range_captions_match_cached_slices_and_keep_original_video_times(exchange):
    _, replies = exchange
    view = ok({**VIEW, "duration": 18_000})
    raw = {"body": [{"from": 0, "content": "x" * 240_001},
                    {"from": 1, "content": "开场"}, {"from": 8, "content": "忽略"},
                    {"from": 9001.25, "content": "讲义"}, {"from": 9002, "content": "结束"}]}
    for _ in range(2):
        replies.extend([view, player(("zh", SUB)), raw])
    ranges = ((1, 8), (9000, 9002))
    track, = asyncio.run(bilibili.caption_tracks(URL, ranges=ranges))
    result = asyncio.run(bilibili.resolve(URL, ranges=ranges))
    text = "[00:00:01] 开场\n[02:30:01] 讲义"
    assert track.sample == result.transcript == text
    cached = f"[00:00:00] x\n{text}\n[02:30:02] 结束"
    assert bilibili.slice_transcript(cached, ranges) == text
    assert bilibili.slice_transcript(cached, ()) == cached
    assert bilibili.slice_transcript(cached, ((3, 8),)) == ""


def test_cached_selection_keeps_multiline_cues_only_until_the_next_timecode():
    cached = "介绍\n[00:00:00] 课前\n其他\n[00:00:01] 第一行\n第二行\n[00:00:02] 结束\n片尾"
    assert bilibili.slice_transcript(cached, ((1, 2),)) == "[00:00:01] 第一行\n第二行"


@pytest.mark.parametrize("ranges", [
    ((0, 7201),), ((1, 1),), ((0, 2), (1, 3)), ((4, 5), (1, 2)), ((0, 9001),),
    ((0, 3601), (4000, 7600)), ((False, 10),), ((1.5, 2),), tuple((i, i + 1) for i in range(11)),
])
def test_invalid_ranges_stop_before_captions_or_audio(exchange, ranges):
    exchange[1].append(ok({**VIEW, "duration": 9000}))
    with pytest.raises(bilibili.VideoError):
        asyncio.run(bilibili.resolve(URL, ranges=ranges))


def test_course_catalog_prefers_public_season_and_skips_paid_or_invalid_episodes(exchange):
    requests, replies = exchange
    other = "BV1DACxzEEy1"
    episode = {"title": "基础", "bvid": BVID, "page": {"page": 1, "duration": 61}}
    series = {"title": "系列课程", "sections": [
        {"episodes": [episode, {"bvid": "https://example.org", "title": "无效链接"}]},
        {"episodes": [episode, {"arc": {"title": "进阶", "bvid": other}, "pages": [
            {"page": 1, "part": "案例", "duration": 80}, {"page": 2, "part": "练习", "duration": 45},
        ]}, {"bvid": "BV2DACxzEEy1", "arc": {"rights": {"pay": 1}}}]},
    ]}
    replies.append(ok({**VIEW, "ugc_season": series}))
    title, parts = asyncio.run(bilibili.course_catalog(URL))
    other_url = URL.replace(BVID, other)
    assert title == "系列课程" and parts == (
        bilibili.Part(1, "基础", 61, URL),
        bilibili.Part(2, "进阶 · P1 案例", 80, other_url),
        bilibili.Part(3, "进阶 · P2 练习", 45, other_url + "?p=2"),
    )
    assert len(requests) == 1


def test_course_catalog_expands_all_pages_from_one_selected_part(exchange):
    exchange[1].append(ok({**VIEW, "pages": [
        {"cid": 42, "part": "入门", "duration": 61}, {"cid": 43, "part": "实践", "duration": 180},
    ]}))
    assert asyncio.run(bilibili.course_catalog(URL + "?p=2")) == (
        "公开课", (bilibili.Part(1, "入门", 61, URL), bilibili.Part(2, "实践", 180, URL + "?p=2")),
    )


def test_course_catalog_includes_selected_part_when_season_lists_only_first_page(exchange):
    episodes = [{"title": "入门", "bvid": BVID, "page": {"page": 1}},
                {"title": "练习", "bvid": "BV1DACxzEEy1"}]
    exchange[1].append(ok({
        **VIEW, "ugc_season": {"title": "合集", "sections": [{"episodes": episodes}]},
        "pages": [{"cid": 42, "part": "上", "duration": 61}, {"cid": 43, "part": "下", "duration": 180}],
    }))
    title, parts = asyncio.run(bilibili.course_catalog(URL + "?p=2"))
    assert title == "合集" and len(parts) == 3
    assert parts[1] == bilibili.Part(2, "入门 · P2 下", 180, URL + "?p=2")
    assert parts[2].title == "练习"


def test_cancelling_a_pending_request_closes_the_response(exchange):
    waiting = asyncio.Event()

    class Pending(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield b"{"
            waiting.set()
            await asyncio.Future()

        async def aclose(self):
            self.closed = True

    stream = Pending()
    exchange[1].append(httpx.Response(200, stream=stream))

    async def cancel():
        task = asyncio.create_task(bilibili.resolve(URL))
        await asyncio.wait_for(waiting.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stream.closed

    asyncio.run(cancel())
