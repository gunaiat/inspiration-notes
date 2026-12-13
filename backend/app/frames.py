"""Local JPEG capture and slide selection for one account's video notes."""

import asyncio
from contextlib import closing, contextmanager
import math
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
import httpx
import imageio_ffmpeg
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app import bilibili, note_sources, notes, playback
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request

router = APIRouter(
    prefix="/api/notes/{note_id}/frames", tags=["notes"],
    dependencies=[Depends(require_local_request)], route_class=PrivateInputRoute,
)

_MAX_VIDEO = 512 * 1024 * 1024
_MAX_IMAGE = 2 * 1024 * 1024
_MAX_FRAMES = 36
_AUTO_COUNT = 12
_MAX_SECONDS = 7200
_SAMPLE_BYTES = 48 * 27 * 3
_CHANGE = 7.0
_scan = asyncio.Lock()
_capture = asyncio.Lock()


class Frame(BaseModel):
    id: str
    seconds: int
    kind: Literal["manual", "auto"]
    text: str


@contextmanager
def _store(owner_id: str, note_id: str, *, write: bool = False):
    with closing(notes._connect()) as db, db:
        if write:
            db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM notes WHERE id=? AND owner_id=?", (note_id, owner_id)).fetchone():
            raise HTTPException(404, "Note not found")
        _ensure_table(db)
        yield db


def _ensure_table(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS note_frames (
            id TEXT PRIMARY KEY,
            note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            seconds INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('manual','auto')),
            image BLOB NOT NULL,
            text TEXT NOT NULL DEFAULT '',
            UNIQUE (note_id, seconds)
        )"""
    )


def _list(db: sqlite3.Connection, note_id: str) -> list[Frame]:
    rows = db.execute("SELECT id, seconds, kind, text FROM note_frames WHERE note_id=? ORDER BY seconds", (note_id,))
    return [Frame(**dict(row)) for row in rows]


def read_image(owner_id: str, note_id: str, frame_id: str) -> bytes:
    with _store(owner_id, note_id) as db:
        row = db.execute("SELECT image FROM note_frames WHERE note_id=? AND id=?", (note_id, frame_id)).fetchone()
        if not row:
            raise HTTPException(404, "Frame not found")
        return row["image"]


def save_text(owner_id: str, note_id: str, frame_id: str, text: str) -> Frame:
    if not text.strip() or len(text) > 20_000:
        raise HTTPException(422, "Invalid frame text")
    with _store(owner_id, note_id, write=True) as db:
        cursor = db.execute(
            "UPDATE note_frames SET text=? WHERE note_id=? AND id=?", (text, note_id, frame_id),
        )
        if not cursor.rowcount:
            raise HTTPException(404, "Frame not found")
        row = db.execute(
            "SELECT id, seconds, kind, text FROM note_frames WHERE note_id=? AND id=?", (note_id, frame_id),
        ).fetchone()
        return Frame(**dict(row))


def _times(db: sqlite3.Connection, note_id: str) -> set[int]:
    times = {row[0] for row in db.execute("SELECT seconds FROM note_frames WHERE note_id=?", (note_id,))}
    if len(times) >= _MAX_FRAMES:
        raise HTTPException(409, "Frame limit")
    return times


def _source(owner_id: str, note_id: str, seconds: int | None = None) -> note_sources.Source:
    source = note_sources.get(owner_id, note_id, include_transcript=False)
    if not source:
        raise HTTPException(404, "Video not found")
    if seconds is not None and source.duration and seconds > source.duration:
        raise HTTPException(422, "Invalid frame time")
    with _store(owner_id, note_id) as db:
        if seconds in _times(db, note_id):
            raise HTTPException(409, "Frame exists")
    return source


def _save(owner_id: str, note_id: str, source_url: str, kind: str, images: list[tuple[int, bytes]]) -> list[Frame]:
    # A note can be deleted or its legacy source edited while a scan is running.
    source = note_sources.get(owner_id, note_id, include_transcript=False)
    if not source or source.url != source_url:
        raise HTTPException(404, "Video not found")
    with _store(owner_id, note_id, write=True) as db:
        insert_images(db, note_id, kind, images)
        return _list(db, note_id)


def insert_images(db: sqlite3.Connection, note_id: str, kind: str, images: list[tuple[int, bytes]]) -> None:
    """Insert with the note transaction, or after checking ownership of an existing note."""
    _ensure_table(db)
    times = _times(db, note_id)
    for seconds, image in images:
        if seconds in times:
            if kind == "manual":
                raise HTTPException(409, "Frame exists")
            continue  # Never replace a manual frame or a previously recognized slide.
        db.execute(
            "INSERT INTO note_frames (id, note_id, seconds, kind, image) VALUES (?, ?, ?, ?, ?)",
            (str(uuid4()), note_id, seconds, kind, image),
        )
        times.add(seconds)
        if len(times) >= _MAX_FRAMES:
            break


async def _download(owner_id: str, note_id: str, source: note_sources.Source, target: Path) -> None:
    try:
        async with playback.public_video(owner_id, note_id, source, max_bytes=_MAX_VIDEO) as chunks:
            with target.open("xb") as output:
                async for chunk in chunks:
                    output.write(chunk)
    except (httpx.TimeoutException, TimeoutError):
        raise HTTPException(504, "Video timeout") from None
    except (bilibili.VideoError, httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError,
            AttributeError, RecursionError, RuntimeError):
        raise HTTPException(502, "Playback unavailable") from None


async def _ffmpeg(path: Path, *args: str, seconds: int | None = None) -> None:
    # Only local files with forced demuxers. Never hand FFmpeg URLs, playlists, or user filenames.
    command = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-xerror",
        "-max_alloc", "67108864", "-max_pixels", "9437184", "-threads", "2", "-filter_threads", "1",
        "-protocol_whitelist", "file", "-f", "mjpeg" if path.suffix == ".jpg" else "mov",
        *(["-ss", str(seconds)] if seconds else []), "-i", path.name,
        "-map", "0:v:0", "-map_metadata", "-1", "-map_chapters", "-1", "-threads", "1", *args,
    ]
    # Windows selector event loops cannot use asyncio.create_subprocess_exec.
    with subprocess.Popen(
        command, cwd=path.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        try:
            while process.poll() is None:
                await asyncio.sleep(0.05)
        finally:
            if process.poll() is None:
                process.kill()
        if process.returncode:
            raise HTTPException(422, "Invalid frame data")


async def _jpeg(path: Path, seconds: int | None = None) -> bytes:
    # Re-encode canvas captures too. Only a single size-limited JPEG without uploaded metadata is stored.
    target = path.parent / "frame.jpg"
    await _ffmpeg(
        path, "-vf", "scale=w='min(iw,1280)':h='min(ih,1280)':force_original_aspect_ratio=decrease:"
        "force_divisible_by=2,setsar=1,format=yuvj420p",
        "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "3", "-f", "image2", "-update", "1",
        "-y", target.name, seconds=seconds,
    )
    if not target.is_file() or not 0 < target.stat().st_size <= _MAX_IMAGE:
        raise HTTPException(422, "Invalid frame data")
    data = target.read_bytes()
    target.unlink()
    return data


def _distance(left: bytes, right: bytes) -> float:
    # Root-mean-square pixel change after downsampling suppresses small compression artifacts.
    return math.dist(left, right) / math.sqrt(len(left))


def _slides(samples: Path) -> list[int]:
    """Prefer significant transitions followed by a stable image and cover the whole timeline."""
    count, remainder = divmod(samples.stat().st_size, _SAMPLE_BYTES)
    if not 0 < count <= _MAX_SECONDS or remainder:
        raise HTTPException(422, "No video frames")
    with samples.open("rb") as file:
        # A stride coprime to 3 samples all color channels and limits the comparison cost.
        views = [file.read(_SAMPLE_BYTES)[::5] for _ in range(count)]
    candidates = []
    stable = set()
    anchor = None
    for i, view in enumerate(views):
        if max(view) < 14 or min(view) > 241:
            continue
        # Compare to the last distinct slide, so small incremental edits can add up.
        change = 255.0 if anchor is None else _distance(view, anchor)
        if change < _CHANGE:
            continue
        anchor = view
        motion = _distance(view, views[i + 1]) if i + 1 < count else _CHANGE
        if motion < _CHANGE:
            stable.add(i)
        candidates.append((i, change / (1 + motion)))
    bins = [[] for _ in range(_AUTO_COUNT)]
    for i, score in candidates:
        # Avoid intermediate fade/animation frames near the settled slide. A video
        # with continuous movement still gets representative frames across time.
        if i not in stable and any(t in stable for t in range(i - 3, i + 4)):
            continue
        bins[i * _AUTO_COUNT // count].append((score, i))
    for group in bins:
        group.sort(reverse=True)
    selected = []
    # Round-robin across time ranges instead of spending the full budget on a fast intro.
    for rank in range(16):
        for group in bins:
            if rank >= len(group):
                continue
            _, i = group[rank]
            if any(_distance(views[i], views[j]) < _CHANGE for j in selected):
                continue
            selected.append(i)
            if len(selected) == _AUTO_COUNT:
                return sorted(selected)
    return sorted(selected)


async def _extract(path: Path) -> list[tuple[int, bytes]]:
    samples = path.parent / "samples.rgb"
    await _ffmpeg(
        path, "-vf", "fps=1:start_time=0:round=up,scale=48:27:flags=area,format=rgb24",
        "-frames:v", str(_MAX_SECONDS), "-f", "rawvideo", samples.name,
    )
    if not samples.is_file():
        raise HTTPException(422, "No video frames")
    times = await run_in_threadpool(_slides, samples)
    if not times:
        raise HTTPException(422, "No video frames")
    return [(t, await _jpeg(path, t)) for t in times]


@router.get("")
def list_frames(note_id: str, x_expected_account: str = Header(), owner_id: str = Depends(require_user)) -> list[Frame]:
    with _store(owner_id, note_id) as db:
        return _list(db, note_id)


@router.get("/{frame_id}", response_class=Response)
def image(note_id: str, frame_id: str, request: Request, owner_id: str = Depends(require_user)) -> Response:
    if request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
        raise HTTPException(403, "Same origin only")
    return Response(read_image(owner_id, note_id, frame_id), media_type="image/jpeg", headers=playback._HEADERS)


@router.delete("/{frame_id}", status_code=204)
def remove(note_id: str, frame_id: str, x_expected_account: str = Header(), owner_id: str = Depends(require_user)) -> Response:
    with _store(owner_id, note_id, write=True) as db:
        if not db.execute("DELETE FROM note_frames WHERE note_id=? AND id=?", (note_id, frame_id)).rowcount:
            raise HTTPException(404, "Frame not found")
    return Response(status_code=204)


@router.post("", status_code=201)
async def capture(
    note_id: str, request: Request, seconds: int = Query(ge=0, le=_MAX_SECONDS),
    x_expected_account: str = Header(), owner_id: str = Depends(require_user),
) -> Frame:
    source = await run_in_threadpool(_source, owner_id, note_id, seconds)
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "image/jpeg":
        raise HTTPException(415, "JPEG required")
    try:
        async with asyncio.timeout(20), _capture:
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > _MAX_IMAGE:
                    raise HTTPException(413, "Image too large")
                raw.extend(chunk)
            if not raw.startswith(b"\xff\xd8\xff") or not raw.endswith(b"\xff\xd9"):
                raise HTTPException(422, "Invalid frame data")
            with TemporaryDirectory(prefix="inspiration-capture-") as folder:
                path = Path(folder) / "canvas.jpg"
                path.write_bytes(raw)
                jpeg = await _jpeg(path)
    except TimeoutError:
        raise HTTPException(504, "Capture timeout") from None
    except (OSError, RuntimeError):
        raise HTTPException(503, "Frame processing unavailable") from None
    rows = await run_in_threadpool(_save, owner_id, note_id, source.url, "manual", [(seconds, jpeg)])
    return next(frame for frame in rows if frame.seconds == seconds)


@router.post("/auto")
async def auto_frames(
    note_id: str, x_expected_account: str = Header(), owner_id: str = Depends(require_user),
) -> list[Frame]:
    source = await run_in_threadpool(_source, owner_id, note_id)
    images = await extract_images(owner_id, note_id, source)
    return await run_in_threadpool(_save, owner_id, note_id, source.url, "auto", images)


async def extract_images(owner_id: str, media_id: str, source: note_sources.Source) -> list[tuple[int, bytes]]:
    if _scan.locked():
        raise HTTPException(429, "Scan in progress")
    try:
        async with _scan, asyncio.timeout(480):
            with TemporaryDirectory(prefix="inspiration-slides-") as folder:
                path = Path(folder) / "video.mp4"
                await _download(owner_id, media_id, source, path)
                return await _extract(path)
    except TimeoutError:
        raise HTTPException(504, "Scan timeout") from None
    except (OSError, RuntimeError):
        raise HTTPException(503, "Frame processing unavailable") from None
