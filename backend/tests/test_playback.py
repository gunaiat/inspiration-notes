"""Offline checks for the note-scoped HTML5 player."""

import asyncio
from collections import deque
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest

from app import bilibili, note_sources, notes, playback

BVID = "BV1xx411c7mD"
URL = f"https://www.bilibili.com/video/{BVID}/?p=2"
CDN = "https://cdn.bilivideo.com/movie.mp4?sign=private"
VIEW = {
    "bvid": BVID, "aid": 2, "title": "公开课", "rights": {"no_share": 0},
    "pages": [{"page": 1, "cid": 42, "duration": 72}, {"page": 2, "cid": 43, "duration": 61}],
}
PART = {"order": 1, "length": 60999, "size": 10, "url": CDN}
PLAY = {"format": "mp4", "timelength": 60999, "durl": [PART]}
KEY = ("alice", "note", URL, 61)


@pytest.fixture
def exchange(monkeypatch):
    requests, replies = [], deque()

    async def respond(request):
        requests.append(request)
        assert request.method == "GET" and request.url.scheme == "https"
        assert request.headers["accept-encoding"] == "identity"
        assert not {"cookie", "authorization", "x-expected-account"}.intersection(request.headers)
        if request.url.host != "api.bilibili.com":
            assert request.url.host == "cdn.bilivideo.com" and "referer" not in request.headers
        await asyncio.sleep(0)
        reply = replies.popleft()
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json={"code": 0, "data": reply})

    def transport(*, trust_env):
        assert not trust_env
        return httpx.MockTransport(respond)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    monkeypatch.setattr(playback, "_cache", {})
    yield requests, replies
    assert not replies


@pytest.fixture
def note(clients):
    alice, *_ = clients
    result = alice.post("/api/notes", json={"title": "公开课", "content": "笔记"}).json()
    with closing(notes._connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (result["id"],)).fetchone()[0]
        note_sources.save(db, owner, result["id"], bilibili.Video("公开课", URL, 61), "private", "captions", "one")
    return result


def test_cookie_only_player_rechecks_account_and_source_for_every_seek(clients, note, exchange):
    alice, bob, guest = clients
    path = f"/api/notes/{note['id']}/playback"
    requests, replies = exchange
    replies.extend([VIEW, PLAY, httpx.Response(200, content=b"0123456789", headers={
        "content-type": "video/mp4", "set-cookie": "secret=private", "location": CDN, "etag": "private",
    })])
    result = alice.get(path, headers={"Sec-Fetch-Site": "same-origin", "Authorization": "private"})
    assert result.status_code == 200 and result.content == b"0123456789"
    assert result.headers["content-type"] == "video/mp4"
    assert result.headers["cache-control"] == "no-store"
    assert result.headers["accept-ranges"] == "bytes"
    assert result.headers["content-length"] == "10"
    assert result.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in result.headers["content-security-policy"]
    assert "private" not in repr(result.headers)
    assert dict(requests[0].url.params) == {"bvid": BVID}
    assert dict(requests[1].url.params) == {
        "bvid": BVID, "cid": "43", "qn": "16", "fnval": "1", "platform": "html5",
    }
    assert str(requests[2].url) == CDN
    for value, expected, body in [
        ("0-0", "0-0", b"0"), ("3-", "3-9", b"3456789"), ("-3", "7-9", b"789"), ("6-15", "6-9", b"6789"),
    ]:
        content_range = f"bytes {expected}/10"
        replies.append(httpx.Response(206, content=body, headers={
            "content-type": "video/mp4", "content-range": content_range,
        }))
        result = alice.get(path, headers={"Range": "bytes=" + value})
        assert result.status_code == 206 and result.content == body
        assert result.headers["content-range"] == content_range
        assert result.headers["content-length"] == str(len(body))
        assert requests[-1].headers["range"] == "bytes=" + expected
    assert len(requests) == 7
    for client, headers, status in [
        (bob, {}, 404), (guest, {}, 401), (alice, {"X-Expected-Account": "bob@example.com"}, 409),
        (alice, {"Host": "remote.example"}, 403), (alice, {"Origin": "https://remote.example"}, 403),
        (alice, {"Sec-Fetch-Site": "same-site"}, 403),
    ]:
        result = client.get(path, headers=headers)
        assert result.status_code == status and result.headers["cache-control"] == "no-store"
    assert alice.delete(path.removesuffix("/playback"), params={"expected_updated_at": note["updated_at"]}).is_success
    assert alice.get(path).status_code == 404


def test_invalid_ranges_and_unsatisfiable_offsets(clients, note, exchange):
    alice, *_ = clients
    path = f"/api/notes/{note['id']}/playback"
    requests, replies = exchange
    for value in ("multi", "bytes=-", "bytes=0-1,5-6", "bytes=1-" + "9" * 30):
        assert alice.get(path, headers={"Range": value}).status_code == 416
    assert not requests
    replies.extend([VIEW, PLAY, httpx.Response(416, content=b"private", headers={"Content-Range": "bytes */10"})])
    for value in ("10-", "5-4", "-0", "2-3"):
        result = alice.get(path, headers={"Range": "bytes=" + value})
        assert result.status_code == 416 and result.headers["content-range"] == "bytes */10"
        assert not result.content and result.headers["cache-control"] == "no-store"


def test_legacy_av_uses_saved_part_and_ignores_user_supplied_media_url(clients, exchange):
    alice, *_ = clients
    content = "视频来源：<https://www.bilibili.com/video/av2?p=2>\n"
    note = alice.post("/api/notes", json={"title": "旧笔记", "content": content}).json()
    path = f"/api/notes/{note['id']}/playback"
    requests, replies = exchange
    replies.extend([VIEW, PLAY, httpx.Response(200, content=b"0123456789", headers={"content-type": "video/mp4"})])
    assert alice.get(path, params={"url": "https://invalid.example/v.mp4"}).status_code == 200
    assert dict(requests[0].url.params) == {"aid": "2"}
    assert requests[1].url.params["cid"] == "43" and str(requests[2].url) == CDN
    assert alice.post("/api/auth/logout").status_code == 204
    assert alice.get(path).status_code == 401


@pytest.mark.parametrize("replies", [
    [httpx.ReadTimeout("private")], [httpx.Response(302, headers={"location": CDN})],
    [{**VIEW, "rights": {"no_share": 1}}], [{**VIEW, "rights": {"pay": 1, "no_share": 0}}],
    [{**VIEW, "rights": {}}], [{**VIEW, "is_upower_exclusive": True}], [{**VIEW, "area_limit": True}],
    [{**VIEW, "rights": {"allow_embed": False, "no_share": 0}}],
    [VIEW, {**PLAY, "is_drm": True}], [VIEW, {**PLAY, "is_preview": True}],
    [VIEW, {**PLAY, "durl": [PART, PART]}], [VIEW, {**PLAY, "timelength": 5000}],
    [VIEW, {**PLAY, "format": "flv"}], [VIEW, {**PLAY, "cid": 42}],
    *[[VIEW, {**PLAY, "durl": [{**PART, **change}]}] for change in [
        {"size": 0}, {"size": 2**34}, {"length": 2000}, {"url": "http://cdn.bilivideo.com/a.mp4"},
        {"url": "https://cdn.bilivideo.com.evil/a.mp4"}, {"url": "https://cdn.bilivideo.com/a.html"},
        {"url": CDN + "&deadline=1"},
    ]],
    [VIEW, PLAY, httpx.Response(302, headers={"location": CDN})],
    [VIEW, PLAY, httpx.Response(403, content=b"private")],
    [VIEW, PLAY, httpx.Response(416, headers={"Content-Range": "bytes */20"})],
    *[[VIEW, PLAY, httpx.Response(206, headers={
        "Content-Type": "video/mp4", "Content-Range": "bytes 0-1/10", "Content-Length": "2", **change,
    })] for change in [
        {"Content-Length": "3"}, {"Content-Type": "text/html"}, {"Content-Range": "bytes 1-2/10"},
        {"Content-Range": "bytes 0-1/1000"}, {"Content-Encoding": "gzip"},
    ]],
])
def test_unavailable_media_fails_closed_without_private_data(exchange, replies):
    exchange[1].extend(replies)
    messages = []

    async def send(message):
        messages.append(message)

    stream = playback._Playback(KEY, playback._RANGE.fullmatch("bytes=0-1"))
    asyncio.run(stream.stream_response(send))
    assert messages[0]["status"] == 502
    assert (b"cache-control", b"no-store") in messages[0]["headers"]
    assert messages[-1]["body"] == b"" and "private" not in repr(messages)


def test_concurrent_resolution_is_account_scoped_and_expires_before_deadline(exchange, monkeypatch):
    requests, replies = exchange
    now = 100
    monkeypatch.setattr(playback, "time", SimpleNamespace(time=lambda: now))
    play = {**PLAY, "durl": [{**PART, "url": CDN + "&deadline=150"}]}
    replies.extend([VIEW, play, VIEW, PLAY, VIEW, PLAY])

    async def check():
        nonlocal now
        async with httpx.AsyncHTTPTransport(trust_env=False) as client:
            first, again = await asyncio.gather(playback._media(client, KEY), playback._media(client, KEY))
            assert first is again and len(requests) == 2 and "private" not in repr(first)
            await playback._media(client, ("bob", *KEY[1:]))
            assert len(requests) == 4
            now = 141
            await playback._media(client, KEY)
            assert len(requests) == 6

    asyncio.run(check())


def test_browser_disconnect_closes_pending_transfer(exchange):
    sent = asyncio.Event()

    class Pending(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield b"012"
            await asyncio.Future()

        async def aclose(self):
            await asyncio.sleep(0)
            self.closed = True

    stream = Pending()
    exchange[1].extend([VIEW, PLAY, httpx.Response(200, stream=stream, headers={
        "content-type": "video/mp4", "content-length": "10",
    })])

    async def receive():
        await sent.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message.get("body") == b"012":
            sent.set()

    response = playback._Playback(KEY, None)
    asyncio.run(asyncio.wait_for(response({"type": "http"}, receive, send), timeout=2))
    assert stream.closed


@pytest.mark.parametrize("body", [b"too short", b"private excess", httpx.ReadError("private")])
def test_bad_stream_is_closed_without_overrun_or_upstream_error_details(exchange, body):
    class Broken(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            if isinstance(body, Exception):
                raise body
            yield body

        async def aclose(self):
            self.closed = True

    stream = Broken()
    exchange[1].extend([VIEW, PLAY, httpx.Response(200, stream=stream, headers={
        "content-type": "video/mp4", "content-length": "10",
    })])
    messages = []

    async def send(message):
        messages.append(message)

    with pytest.raises(RuntimeError, match="Incomplete video stream") as exc:
        asyncio.run(playback._Playback(KEY, None).stream_response(send))
    assert stream.closed and exc.value.__context__ is None
    assert "private" not in repr(messages)
