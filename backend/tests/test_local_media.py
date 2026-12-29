"""Real local FFmpeg probes, synthetic tracks and account-bound ephemeral uploads."""

import asyncio
from contextlib import closing
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import quote

import imageio_ffmpeg
import pytest
from fastapi import HTTPException

from app import bilibili, local_media, media_http
from app.database import connect

ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}
API = "/api/local-media"


def _make(extension="mp4", *, captions=True, audio=True):
    with TemporaryDirectory() as folder:
        output = Path(folder) / f"media.{extension}"
        cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error"]
        if audio:
            cmd += ["-f", "lavfi", "-i", "sine=frequency=425:duration=5"]
        if captions:
            subs = Path(folder) / "input.srt"
            subs.write_text(
                "1\n00:00:00,000 --> 00:00:01,000\n课前准备\n\n"
                "2\n00:00:02,000 --> 00:00:03,000\n第一行\n第二行\n\n"
                "3\n00:00:03,000 --> 00:00:04,000\n总结\n", encoding="utf-8",
            )
            cmd += ["-i", str(subs), "-c:s", "mov_text" if extension == "mp4" else "srt",
                    "-metadata:s:s:0", "language=zho"]
        if extension == "avi":
            cmd += ["-c:a", "pcm_s16le"]
        subprocess.run([*cmd, str(output)], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return output.read_bytes()


@pytest.fixture(scope="module")
def media():
    return _make()


def _owner():
    with closing(connect()) as db:
        return db.execute("SELECT id FROM auth_users WHERE email=?", (ALICE["X-Expected-Account"],)).fetchone()[0]


def _upload(client, media, name="我的课程.MP4", headers=ALICE):
    return client.post(API, content=media, headers={
        **headers, "X-File-Name": quote(name), "Content-Type": "application/octet-stream",
    })


def _empty():
    return not local_media._root().exists() or not any(local_media._root().iterdir())


def test_upload_requires_authenticated_local_request_and_rejects_invalid_input(clients, media, monkeypatch):
    alice, bob, guest = clients
    for client, headers, status in (
        (bob, ALICE, 409), (guest, ALICE, 401), (alice, {}, 422), (alice, {**ALICE, "Origin": "https://remote.test"}, 403),
    ):
        assert _upload(client, media, headers=headers).status_code == status
    for bad in ("../unsafe.mp4", r"C:\secret.mp4", "other.pdf", "x\x00.avi", "x.mp4\nsub.srt"):
        assert _upload(alice, media, bad).status_code == 422
    for data in (b"", b"#EXTM3U\nfile:///private\n", b"invalid audio file"):
        assert _upload(alice, data).status_code == 422
    monkeypatch.setattr(local_media, "_MAX_SIZE", 10)
    assert _upload(alice, media).status_code == 413
    assert _upload(alice, iter([b"012345", b"78912"])).status_code == 413
    assert _empty()


def test_private_upload_track_selection_and_lifetime(clients, media):
    alice, bob, _ = clients
    owner = _owner()
    result = _upload(alice, media)
    assert result.status_code == 201, result.text
    assert result.headers["Cache-Control"] == "no-store"
    data = result.json()
    url = local_media.validate_url(data["url"])
    assert data == dict(title="我的课程", url=url, duration=5, size=len(media), has_audio=True, has_subtitles=True)
    assert "我的课程" not in url and "mp4" not in url
    file = local_media.path(owner, url)
    assert file.is_file() and file.suffix == ".mp4" and "我的课程" not in file.name
    local_media.claim(owner, url, "job")
    with pytest.raises(HTTPException) as conflict:
        local_media.claim(owner, url, "other")
    assert conflict.value.status_code == 409
    assert _upload(alice, media).status_code == 409
    assert alice.request("DELETE", API, headers=ALICE, json={"url": url}).status_code == 204
    assert bob.request("DELETE", API, headers=BOB, json={"url": url}).status_code == 204
    assert local_media.path(owner, url) == file
    with pytest.raises(bilibili.VideoError):
        asyncio.run(local_media.metadata(url, owner="someone else"))
    with pytest.raises(ValueError):
        local_media.validate_url(url + "/../private")
    info, selected = asyncio.run(local_media.metadata(url, owner=owner))
    assert selected == 1 and info.parts[0].url == url and info.parts[0].duration == 5
    ranges = ((0, 1), (2, 3))
    [track] = asyncio.run(local_media.caption_tracks(url, owner=owner, ranges=ranges))
    assert "中文" in track.language
    assert track.sample == "[00:00:00] 课前准备\n[00:00:02] 第一行 第二行"
    clip = asyncio.run(local_media.resolve(url, owner=owner, ranges=ranges, source=track.id))
    assert clip.transcript == track.sample and not clip.audio_url
    full = asyncio.run(local_media.resolve(url, owner=owner))
    assert "[00:00:03] 总结" in full.transcript
    audio = asyncio.run(local_media.resolve(url, owner=owner, source="asr"))
    assert audio.audio_url == url and not audio.transcript
    with pytest.raises(bilibili.VideoError):
        asyncio.run(local_media.resolve(url, owner=owner, source="1" * 16))
    with pytest.raises(bilibili.VideoError):
        asyncio.run(local_media.resolve(url, owner=owner, ranges=((0, 6),)))
    local_media.release(owner, url, "other")
    assert file.exists()
    local_media.release(owner, url, "job")
    assert not file.exists()
    with pytest.raises(HTTPException) as expired:
        local_media.claim(owner, url, "resume")
    assert expired.value.status_code == 409
    assert _upload(alice, media, "renamed.mp4").json()["url"] == url
    assert _upload(bob, media, headers=BOB).json()["url"] != url
    assert _upload(alice, media + b"\0").json()["url"] != url


def test_unclaimed_preview_cleanup_and_expiration(clients, media, monkeypatch):
    alice = clients[0]
    owner = _owner()
    url = _upload(alice, media).json()["url"]
    assert alice.request("DELETE", API, headers=ALICE, json={"url": url}).status_code == 204
    assert _empty()
    _upload(alice, media)
    monkeypatch.setattr(local_media, "monotonic", lambda: float("inf"))
    local_media._cleanup()
    assert _empty()
    with pytest.raises(bilibili.VideoError):
        local_media.path(owner, url)


def test_local_embedded_text_without_audio(clients):
    item = _upload(clients[0], _make("mkv", audio=False), "字幕.mkv").json()
    assert not item["has_audio"] and item["has_subtitles"]
    owner = _owner()
    assert "第一行" in asyncio.run(local_media.resolve(item["url"], owner=owner)).transcript
    with pytest.raises(bilibili.VideoError, match="没有音轨"):
        asyncio.run(local_media.resolve(item["url"], owner=owner, source="asr"))


@pytest.mark.parametrize("extension", ["mp4", "mov", "mkv", "avi", "webm", "mp3", "wav", "m4a", "aac", "flac"])
def test_supported_demuxers_probe_audio_without_external_services(extension, tmp_path):
    source = tmp_path / ("private." + extension)
    source.write_bytes(_make(extension, captions=False))
    duration, audio, tracks = asyncio.run(local_media._probe(source))
    assert 5 <= duration <= 6 and audio and not tracks


def test_direct_is_private_checks_url_and_cleans_up_failed_download(clients, monkeypatch, media):
    alice = clients[0]
    link = "https://cdn.example.com/private/sample.mp4"

    async def download(url, destination, *, on_progress):
        assert url == link
        destination.write_bytes(media)
        await on_progress(len(media), len(media))

    monkeypatch.setattr(media_http, "download_direct", download)
    for invalid in ("https://127.0.0.1/private.mp3", link + "?token=secret", "file:///local.mp4", "http://cdn.example.org/x.mp4"):
        result = alice.post(API + "/direct", headers=ALICE, json={"url": invalid})
        assert result.status_code == 422 and invalid not in result.text
    imported = alice.post(API + "/direct", headers=ALICE, json={"url": link})
    assert imported.status_code == 201 and "cdn.example" not in imported.text
    assert imported.json()["title"] == "sample"
    url = _upload(alice, media).json()["url"]
    assert imported.json()["url"] == url
    assert len(list(local_media._root().iterdir())) == 1
    local_media.release(_owner(), url)
    assert _empty()

    async def fail(url, destination, *, on_progress):
        destination.write_bytes(b"partial")
        raise bilibili.VideoError("模拟下载失败")

    monkeypatch.setattr(media_http, "download_direct", fail)
    assert alice.post(API + "/direct", headers=ALICE, json={"url": link}).status_code == 422
    assert _empty()
