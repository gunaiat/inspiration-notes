"""Network boundaries for public video and user-selected HTTPS media."""

import asyncio
import socket
from unittest.mock import AsyncMock

import httpx
import pytest

from app import bilibili, media_http


LINK = "https://cdn.example.org/path/lecture.mp4"
TRACK = "https://www.youtube.com/api/timedtext?sig=private"
AUDIO = "https://cdn.googlevideo.com/audio?sig=private"


@pytest.mark.parametrize("url", [
    "file:///c:/lecture.mp4", "http://cdn.example.org/lecture.mp4", "https://127.0.0.1/lesson.wav",
    "https://[::1]/a.mp4", "https://user:secret@cdn.example.org/lecture.mp4", LINK + "?credential=x",
    LINK + "#secret", "https://example.local/test.mp3", "https://cdn.example.org:4443/a.m4a",
    "https://cdn.example.org/list.m3u8", "https://cdn.example.org/%2e%2e/a.mp4",
    "https://cdn.example.org/test%0A.mp4", "https://cdn.example.org/.wav",
])
def test_direct_links_require_unambiguous_public_https(url):
    with pytest.raises(ValueError):
        media_http.validate_direct(url)


def mock_network(monkeypatch, response, ips=("8.8.8.8",)):
    answers = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 443)) for ip in ips]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: answers)
    transport = AsyncMock(return_value=response)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    return transport


@pytest.mark.parametrize("ips", [(), ("10.1.1.2",), ("8.8.8.8", "127.0.0.1"), ("198.18.1.1",), ("::1",)])
def test_direct_media_refuses_all_mixed_or_nonpublic_dns(monkeypatch, tmp_path, ips):
    transport = mock_network(monkeypatch, httpx.Response(200, content=b"abc"), ips)
    with pytest.raises(bilibili.VideoError):
        asyncio.run(media_http.download_direct(LINK, tmp_path / "out.mp4"))
    transport.assert_not_awaited()


def test_pins_dns_keeps_tls_hostname_omits_secrets_and_reports_progress(monkeypatch, tmp_path):
    transport = mock_network(monkeypatch, httpx.Response(200, content=b"test", headers={"content-type": "video/mp4"}))
    path = tmp_path / "out.mp4"
    progress = AsyncMock()
    asyncio.run(media_http.download_direct(LINK, path, on_progress=progress))
    assert path.read_bytes() == b"test"
    progress.assert_awaited_once_with(4, 4)
    request = transport.await_args.args[0]
    assert request.url.host == "8.8.8.8" and request.headers["Host"] == request.extensions["sni_hostname"] == "cdn.example.org"

    transport = mock_network(monkeypatch, httpx.Response(200, content=b"{}"), ("198.18.1.1",))
    asyncio.run(media_http.read(TRACK, "youtube", headers={"Authorization": "secret", "Cookie": "private"}))
    request = transport.await_args.args[0]
    assert request.url.host == "198.18.1.1" and request.headers["Host"] == "www.youtube.com"
    assert "authorization" not in request.headers and "cookie" not in request.headers


@pytest.mark.parametrize("status,headers", [
    (302, {"Location": "https://localhost/"}), (200, {"Content-Encoding": "gzip"}),
    (200, {"Content-Range": "bytes 0-1/5"}), (200, {"Content-Length": "5"}),
    (200, {"Content-Type": "text/html"}), (206, {}), (403, {}),
])
def test_no_redirect_or_partial_download(monkeypatch, tmp_path, status, headers):
    transport = mock_network(monkeypatch, httpx.Response(status, stream=httpx.ByteStream(b"ab"), headers=headers))
    with pytest.raises(bilibili.VideoError) as failed:
        asyncio.run(media_http.download(AUDIO, tmp_path / "audio"))
    transport.assert_awaited_once()
    assert "private" not in str(failed.value)


def test_media_and_metadata_hosts_are_not_interchangeable(monkeypatch, tmp_path):
    transport = mock_network(monkeypatch, httpx.Response(200, content=b"ok"))
    with pytest.raises(bilibili.VideoError):
        asyncio.run(media_http.read(AUDIO, "youtube"))
    with pytest.raises(bilibili.VideoError):
        asyncio.run(media_http.download(TRACK, tmp_path / "file.mp4"))
    with pytest.raises(bilibili.VideoError):
        asyncio.run(media_http.read("https://www.douyin.com/video/1", "youtube"))
    transport.assert_not_awaited()
    monkeypatch.setattr(media_http, "MAX_BYTES", 1)
    with pytest.raises(bilibili.VideoError, match="256 MiB"):
        asyncio.run(media_http.download(AUDIO, tmp_path / "audio.mp4"))
    transport.assert_awaited_once()
