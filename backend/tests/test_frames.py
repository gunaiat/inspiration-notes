"""Exercise note-bound slide extraction with a synthetic local MP4, not an external CDN."""

import asyncio
from contextlib import closing
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import HTTPException
import httpx
import imageio_ffmpeg
import pytest

from app import bilibili, frames, note_sources, notes, playback

ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}
JPEG = {**ALICE, "Content-Type": "image/jpeg"}
URL = "https://www.bilibili.com/video/BV1xx411c7mD/?p=2"
CDN = "https://cdn.bilivideo.com/video.mp4?sign=private"


@pytest.fixture
def video(clients):
    alice, *_ = clients
    note = alice.post("/api/notes", json={"title": "公开课", "content": "笔记"}).json()
    with closing(notes._connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (note["id"],)).fetchone()[0]
        note_sources.save(db, owner, note["id"], bilibili.Video("公开课", URL, 9), "test", "captions", "one")
    return SimpleNamespace(note=note, owner=owner, id=note["id"], path=f"/api/notes/{note['id']}/frames")


@pytest.fixture(scope="module")
def movie(tmp_path_factory):
    # The third slide repeats the first one. Only the first two should be saved.
    path = tmp_path_factory.mktemp("slides") / "slides.mp4"
    subprocess.run([
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "color=red:r=10:s=320x180:d=3[v0];color=blue:r=10:s=320x180:d=3[v1];"
        "color=red:r=10:s=320x180:d=3[v2];[v0][v1][v2]concat=n=3:v=1:a=0",
        "-c:v", "libx264", str(path),
    ], check=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    jpeg = asyncio.run(frames._jpeg(path, 4))
    return path.read_bytes(), jpeg


@pytest.fixture
def mp4(monkeypatch, movie, video):
    content, _ = movie
    media = playback._Media(CDN, len(content), time.time() + 25)
    resolved = AsyncMock(return_value=media)
    monkeypatch.setattr(playback, "_media", resolved)

    async def respond(request):
        assert str(request.url) == CDN
        assert not {"cookie", "authorization", "referer", "x-expected-account"}.intersection(request.headers)
        return httpx.Response(200, content=content, headers={"Content-Type": "video/mp4"})

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(respond))
    return resolved


def test_detects_scene_changes_deduplicates_and_preserves_manual_images(clients, video, mp4, movie):
    alice = clients[0]
    captured = alice.post(video.path, headers=JPEG, params={"seconds": 1}, content=movie[1])
    assert captured.status_code == 201 and captured.json()["kind"] == "manual"
    result = alice.post(video.path + "/auto?url=https://ignored.example", headers=ALICE)
    assert result.status_code == 200
    assert [(f["seconds"], f["kind"]) for f in result.json()] == [(0, "auto"), (1, "manual"), (3, "auto")]
    assert mp4.await_args.args[1] == (video.owner, video.id, URL, 9)
    first, manual, last = result.json()
    assert manual == captured.json()
    assert first["text"] == ""
    assert "private" not in result.text and "image" not in result.text
    assert alice.get(video.path + "/" + first["id"]).content != alice.get(video.path + "/" + last["id"]).content
    saved = frames.save_text(video.owner, video.id, first["id"], "OCR 公式")
    assert saved.text == "OCR 公式"
    again = alice.post(video.path + "/auto", headers=ALICE)
    assert again.json() == [saved.model_dump(), manual, last]
    assert alice.get(video.path, headers=ALICE).json() == again.json()


def test_manual_upload_reencodes_and_keeps_images_and_recognition_private(clients, video, movie):
    alice, bob, guest = clients
    jpeg = movie[1]
    # Add an untrusted JPEG COM segment, which must not survive the transcode.
    with_metadata = jpeg[:2] + b"\xff\xfe\x00\x09private" + jpeg[2:]
    result = alice.post(video.path + "?seconds=4", headers=JPEG, content=with_metadata)
    assert result.status_code == 201
    fid = result.json()["id"]
    assert result.json() == {"id": fid, "kind": "manual", "text": "", "seconds": 4}
    image_path = video.path + "/" + fid
    picture = alice.get(image_path)
    assert picture.status_code == 200 and picture.content.startswith(b"\xff\xd8")
    assert b"private" not in picture.content
    assert picture.headers["content-type"] == "image/jpeg"
    assert picture.headers["cache-control"] == "no-store"
    assert picture.headers["cross-origin-resource-policy"] == "same-origin"
    assert picture.headers["x-content-type-options"] == "nosniff"
    assert picture.content == frames.read_image(video.owner, video.id, fid)
    assert alice.get(image_path, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert guest.get(image_path).status_code == 401
    assert bob.get(image_path).status_code == 404
    assert bob.get(video.path, headers=BOB).status_code == 404
    assert bob.delete(image_path, headers=BOB).status_code == 404
    other = alice.post("/api/notes", json={"title": "其他笔记", "content": ""}).json()
    unrelated = f"/api/notes/{other['id']}/frames/{fid}"
    assert alice.get(unrelated).status_code == 404
    assert alice.delete(unrelated, headers=ALICE).status_code == 404
    assert bob.post(video.path + "/auto", headers=BOB).status_code == 404
    assert alice.post(video.path + "/auto", headers=BOB).status_code == 409
    assert alice.post(video.path + "/auto").status_code == 422
    assert alice.get(video.path).status_code == 422
    assert alice.delete(image_path).status_code == 422
    assert alice.get(video.path, headers=BOB).status_code == 409
    for operation in (frames.read_image, lambda *args: frames.save_text(*args, "test")):
        with pytest.raises(HTTPException) as exc:
            operation("wrong-account", video.id, fid)
        assert exc.value.status_code == 404
    for bad_text in (" ", "x" * 20_001):
        with pytest.raises(HTTPException) as exc:
            frames.save_text(video.owner, video.id, fid, bad_text)
        assert exc.value.status_code == 422
    assert alice.delete(image_path, headers=ALICE).status_code == 204
    assert alice.get(image_path).status_code == 404
    with pytest.raises(HTTPException) as exc:
        frames.save_text(video.owner, video.id, fid, "late recognition")
    assert exc.value.status_code == 404
    assert alice.get(video.path, headers=ALICE).json() == []


def test_invalid_uploads_and_nonvideo_notes_are_rejected(clients, video):
    alice = clients[0]
    for second, mime, body, status in [
        ("1", "image/png", b"private", 415),
        ("0", "image/jpeg", b"private", 422),
        ("0", "image/jpeg", b"\xff\xd8\xffprivate\xff\xd9", 422),
        ("10", "image/jpeg", b"private", 422),
        ("-1", "image/jpeg", b"private", 422),
        ("1.2", "image/jpeg", b"private", 422),
        ("0", "image/jpeg", b"x" * (frames._MAX_IMAGE + 1), 413),
    ]:
        result = alice.post(video.path, params={"seconds": second}, headers={**ALICE, "Content-Type": mime}, content=body)
        assert result.status_code == status and "private" not in result.text
    n = alice.post("/api/notes", json={"title": "普通笔记", "content": ""}).json()
    path = f"/api/notes/{n['id']}/frames"
    assert alice.post(path + "/auto", headers=ALICE).status_code == 404
    assert alice.post(path + "?seconds=0", headers=JPEG, content=b"other").status_code == 404


def test_duplicate_times_note_limit_and_cascade(clients, video, monkeypatch, movie):
    alice = clients[0]
    monkeypatch.setattr(frames, "_MAX_FRAMES", 2)
    one = alice.post(video.path + "?seconds=0", headers=JPEG, content=movie[1])
    assert one.status_code == 201
    duplicate = alice.post(video.path + "?seconds=0", headers=JPEG, content=movie[1])
    assert duplicate.status_code == 409 and duplicate.json()["detail"] == "Frame exists"
    rows = frames._save(video.owner, video.id, URL, "auto", [(i, movie[1]) for i in (0, 1, 2)])
    assert len(rows) == 2 and rows[0].model_dump() == one.json()
    limit = alice.post(video.path + "/auto", headers=ALICE)
    assert limit.status_code == 409 and limit.json()["detail"] == "Frame limit"
    deleted = alice.delete("/api/notes/" + video.id, params={"expected_updated_at": video.note["updated_at"]})
    assert deleted.status_code == 204
    with closing(notes._connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM note_frames").fetchone()[0] == 0
    with pytest.raises(HTTPException) as exc:
        frames._save(video.owner, video.id, URL, "manual", [(0, movie[1])])
    assert exc.value.status_code == 404


def test_bounded_automatic_requests_and_private_upstream_failures(clients, video, monkeypatch):
    alice = clients[0]
    path = video.path + "/auto"
    media = AsyncMock(return_value=playback._Media(CDN, frames._MAX_VIDEO + 1, time.time() + 10))
    monkeypatch.setattr(playback, "_media", media)
    request = AsyncMock(side_effect=AssertionError("must check upper bound before downloading"))
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(request))
    assert alice.post(path, headers=ALICE).status_code == 413
    request.assert_not_awaited()
    for error, status in [(ValueError(CDN), 502), (httpx.ReadTimeout(CDN), 504), (httpx.ReadError(CDN), 502)]:
        media.side_effect = error
        result = alice.post(path, headers=ALICE)
        assert result.status_code == status and "private" not in result.text
    monkeypatch.setattr(frames, "_scan", SimpleNamespace(locked=lambda: True))
    assert alice.post(path, headers=ALICE).status_code == 429
    assert alice.get(video.path, headers=ALICE).json() == []


def test_failed_scan_cleans_temporary_media_and_commits_no_partial_frames(clients, video, mp4, monkeypatch):
    seen = []
    jpeg = frames._jpeg

    async def interrupt(path, seconds):
        seen.append(path)
        if len(seen) == 2:
            raise TimeoutError("private")
        return await jpeg(path, seconds)

    monkeypatch.setattr(frames, "_jpeg", interrupt)
    result = clients[0].post(video.path + "/auto", headers=ALICE)
    assert result.status_code == 504 and "private" not in result.text
    assert len(seen) == 2 and not seen[0].parent.exists()
    assert clients[0].get(video.path, headers=ALICE).json() == []


def test_slide_selection_suppresses_blank_frames_and_near_repeats(tmp_path):
    raw = tmp_path / "slides.rgb"
    raw.write_bytes(b"".join(bytes([v]) * frames._SAMPLE_BYTES for v in (0, 50, 51, 52, 255, 99, 51, 100)))
    assert frames._slides(raw) == [1, 5]
    raw.write_bytes(b"\x00" * frames._SAMPLE_BYTES)
    assert frames._slides(raw) == []
    raw.write_bytes(b"\x01")
    with pytest.raises(HTTPException) as exc:
        frames._slides(raw)
    assert exc.value.status_code == 422


def test_keeps_settled_slides_instead_of_intermediate_fades_and_tracks_slow_changes(tmp_path):
    raw = tmp_path / "slides.rgb"
    fade = (0, 0, 40, 80, 110, 180, 180, 180, 180, 120, 90, 60, 60, 60, 60, 60, 60, 0)
    raw.write_bytes(b"".join(bytes([v]) * frames._SAMPLE_BYTES for v in fade))
    assert frames._slides(raw) == [5, 11]
    raw.write_bytes(b"".join(bytes([v]) * frames._SAMPLE_BYTES for v in (40, 41, 43, 45, 48, 49, 49)))
    assert frames._slides(raw) == [0, 4]


def test_auto_budget_covers_both_ends_of_the_video(tmp_path):
    raw = tmp_path / "slides.rgb"
    samples = [bytes([30 + 8 * i]) * frames._SAMPLE_BYTES * 2 for i in range(24)]
    raw.write_bytes(b"".join(samples))
    times = frames._slides(raw)
    assert len(times) == 12 and times == sorted(times)
    assert times[0] == 0 and times[-1] >= 44
