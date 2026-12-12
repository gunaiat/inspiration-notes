"""Offline tests for public Bilibili metadata, captions and DASH selection."""

import asyncio
from collections import deque

import httpx
import pytest

from app import bilibili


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
