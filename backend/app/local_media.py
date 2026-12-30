"""Short-lived, account-scoped local uploads. No user paths or public download route."""

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from hashlib import sha256
from html import unescape
import os
from pathlib import Path
import re
import subprocess
from threading import RLock
from time import monotonic
from urllib.parse import unquote
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
import imageio_ffmpeg
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from app import bilibili, media_http
from app.auth import require_user
from app.database import DEFAULT_DATABASE
from app.local_access import PrivateInputRoute, require_local_request
from app.private_file import create_private_file

router = APIRouter(
    prefix="/api/local-media", tags=["video"], dependencies=[Depends(require_local_request)],
    route_class=PrivateInputRoute,
)
_FORMATS = {
    ".mp4": "mov", ".m4a": "mov", ".mov": "mov", ".mkv": "matroska", ".webm": "matroska",
    ".avi": "avi", ".mp3": "mp3", ".wav": "wav", ".aac": "aac", ".flac": "flac",
}
_TEXT = {"subrip", "ass", "ssa", "text", "mov_text", "webvtt", "srt"}
_LANGUAGES = {
    "zh": "中文", "zho": "中文", "chi": "中文", "chs": "简体中文", "cht": "繁体中文",
    "eng": "英语", "en": "英语", "jpn": "日语", "kor": "韩语", "und": "未标注语言",
}
_MAX_SIZE = 1024**3
_TTL = 30 * 60
_PREFIX = "local-media://"
_URI = re.compile(r"local-media://[0-9a-f]{64}")
_STREAM = re.compile(
    r"^  Stream #0:(\d{1,4})(?:\[[^\]\r\n]{1,24}\])?(?:\(([^)\r\n]{1,32})\))?: "
    r"(Audio|Subtitle): ([a-zA-Z0-9_]+)", re.M,
)
_INVALID = "无法读取音视频，请检查文件格式及完整性，或转换为 MP4、MP3 后重试。"
_EXPIRED = "本地文件已清理或不存在，请重新选择原文件。"


@dataclass(frozen=True)
class _Track:
    index: int
    language: str

    @property
    def id(self) -> str:
        return f"{self.index:016x}"


@dataclass
class _Media:
    owner: str
    file: Path = field(repr=False)
    title: str
    size: int
    duration: int
    has_audio: bool
    tracks: tuple[_Track, ...]
    expires: float
    job: str | None = None


# Single API worker, just like video_jobs. A stable ID lets an interrupted job
# accept an identical re-upload without retaining the original bytes on disk.
_lock = RLock()
_files: dict[str, _Media] = {}
_uploads: dict[Path, str] = {}


def _root() -> Path:
    db = Path(os.environ.get("INSPIRATION_NOTES_DB_PATH", str(DEFAULT_DATABASE)))
    return db.resolve().with_name(db.name + ".media")


def validate_url(url: str) -> str:
    if not isinstance(url, str) or not _URI.fullmatch(url):
        raise ValueError("请选择有效的本地文件。")
    return url


def demuxer(source: Path) -> str:
    # Never let FFmpeg auto-detect playlists, scripts or other indirect inputs.
    return _FORMATS[source.suffix.lower()]


def _discard(file: Path) -> None:
    # Windows may still have an FFmpeg handle open during a cancelled preview.
    # The next sweep will retry any orphan without touching unrelated files.
    with suppress(OSError):
        file.unlink(missing_ok=True)


def _cleanup(*, closing: bool = False) -> None:
    with _lock:
        root = _root()
        for url, item in list(_files.items()):
            if item.file.parent == root and (closing or (not item.job and item.expires <= monotonic())):
                del _files[url]
                _discard(item.file)
        if not root.is_dir() or root.is_symlink():
            return
        live = set(_uploads) | {item.file for item in _files.values()}
        # A crash can leave a previously staged file with no in-memory owner.
        for file in root.iterdir():
            if (file not in live and re.fullmatch(r"upload-[0-9a-f]{32}\.[a-z0-9]+", file.name)
                    and file.suffix in _FORMATS and not file.is_symlink()):
                _discard(file)


async def _sweep() -> None:
    while True:
        await asyncio.sleep(60)
        await run_in_threadpool(_cleanup)


@asynccontextmanager
async def lifespan():
    await run_in_threadpool(_cleanup)
    timer = asyncio.create_task(_sweep())
    try:
        yield
    finally:
        timer.cancel()
        with suppress(asyncio.CancelledError):
            await timer
        await run_in_threadpool(_cleanup, closing=True)


def _find(owner: str, url: str) -> _Media | None:
    item = _files.get(url)
    if not item or item.owner != owner:
        return None
    if not item.job and item.expires <= monotonic():
        del _files[url]
        _discard(item.file)
        return None
    return item if item.file.is_file() else None


def _require(owner: str, url: str) -> _Media:
    with _lock:
        item = _find(owner, url)
        if item is None:
            raise bilibili.VideoError(_EXPIRED)
        return item


def claim(owner: str, url: str, task_id: str) -> str:
    with _lock:
        item = _find(owner, url)
        if item is None:
            raise HTTPException(409, "Local media unavailable")
        if item.job and item.job != task_id:
            raise HTTPException(409, "Local media busy")
        item.job = task_id
        return item.title


def release(owner: str, url: str, task_id: str | None = None) -> None:
    # An ordinary DELETE may discard only a preview, never an active job.
    with _lock:
        item = _files.get(url)
        if item and item.owner == owner and item.job == task_id:
            del _files[url]
            _discard(item.file)


def path(owner: str, url: str) -> Path:
    return _require(owner, url).file


async def _ffmpeg(file: Path, args: list[str], *, probe: bool) -> str:
    command = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-hide_banner", "-v", "info" if probe else "error",
        "-max_alloc", "67108864", "-protocol_whitelist", "file", "-f", demuxer(file), "-i", file.name,
        *args,
    ]
    limit = 128 * 1024 if probe else 4 * 1024 * 1024
    # Bound output and runtime independently. Support the Windows selector
    # event loop and stop the child even if a reading request is cancelled.
    try:
        with subprocess.Popen(
            command, cwd=file.parent, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL if probe else subprocess.PIPE,
            stderr=subprocess.PIPE if probe else subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            stream = process.stderr if probe else process.stdout
            try:
                async with asyncio.timeout(30):
                    result = await asyncio.to_thread(stream.read, limit + 1)
                    if len(result) > limit:
                        raise bilibili.VideoError("媒体信息或内置字幕过长，请先分割文件。")
                    if await asyncio.to_thread(process.wait):
                        raise bilibili.VideoError(_INVALID)
            finally:
                if process.poll() is None:
                    process.kill()
    except (OSError, RuntimeError, TimeoutError):
        raise bilibili.VideoError("无法处理本地文件，请检查 FFmpeg 或换用较短的文件。") from None
    return result.decode("utf-8", errors="replace").replace("\r", "")


async def _probe(file: Path) -> tuple[int, bool, tuple[_Track, ...]]:
    raw = await _ffmpeg(file, [
        "-t", "0", "-map", "0:a:0?", "-map", "0:s?", "-c", "copy", "-f", "null", "-",
    ], probe=True)
    info = raw.partition("\nStream mapping:")[0]
    match = re.search(r"^  Duration: (\d{2}):([0-5]\d):([0-5]\d)\.(\d+)", info, re.M)
    if not match:
        raise bilibili.VideoError(_INVALID)
    h, m, s, fraction = map(int, match.groups())
    duration = h * 3600 + m * 60 + s + bool(fraction)
    if not 1 <= duration <= 359999:
        raise bilibili.VideoError(_INVALID)
    audio = False
    tracks = []
    for idx, language, kind, codec in _STREAM.findall(info):
        if kind == "Audio":
            audio = True
        elif codec in _TEXT and len(tracks) < 8:
            label = _LANGUAGES.get(language.lower() or "und", language)
            tracks.append(_Track(int(idx), label))
    if not audio and not tracks:
        raise bilibili.VideoError("未找到可用的音轨或内置文本字幕。")
    tracks.sort(key=lambda track: "中文" not in track.language)
    return duration, audio, tuple(tracks)


async def metadata(url: str, *, owner: str) -> tuple[bilibili.Metadata, int]:
    item = _require(owner, url)
    part = bilibili.Part(1, item.title, item.duration, url)
    return bilibili.Metadata(item.title, "", "", (part,)), 1


async def _captions(
    item: _Media, track: _Track, ranges: bilibili.Ranges, *, preview: bool = False,
) -> tuple[str, int]:
    srt = await _ffmpeg(item.file, ["-map", f"0:{track.index}", "-c:s", "srt", "-f", "srt", "pipe:1"], probe=False)
    lines = []
    size = invalid = 0
    for block in re.split(r"\n{2,}", srt):
        match = re.match(r"\d+\n(\d{2}:[0-5]\d:[0-5]\d),\d{3} --> [^\n]+\n(.*)", block, re.S)
        if not match:
            if block.strip():
                invalid += 1
            continue
        h, m, s = map(int, match[1].split(":"))
        second = h * 3600 + m * 60 + s
        if second >= item.duration:
            invalid += 1
            continue
        if ranges and not any(start <= second < end for start, end in ranges):
            continue
        text = " ".join(unescape(re.sub(r"</?(?:b|u|i|font)(?: [^>]*)?>", "", match[2], flags=re.I)).split())
        if not text:
            continue
        line = f"[{match[1]}] {text}"
        if preview:
            lines.append(line[:200])
            if len(lines) >= 6:
                break
        else:
            size += len(line) + bool(lines)
            if size > bilibili.MAX_TRANSCRIPT_CHARS:
                raise bilibili.VideoError("所选字幕过长，请缩小时间范围。")
            lines.append(line)
    return "\n".join(lines), invalid


async def caption_tracks(
    url: str, *, owner: str, ranges: bilibili.Ranges = (),
) -> tuple[bilibili.CaptionTrack, ...]:
    item = _require(owner, url)
    if ranges:
        bilibili.validate_ranges(ranges, item.duration)
    available = []
    for track in item.tracks:
        sample, _ = await _captions(item, track, ranges, preview=True)
        if sample:
            available.append(bilibili.CaptionTrack(track.id, "内置 · " + track.language, False, sample))
    return tuple(available)


async def inspect_sources(url: str, *, owner: str, ranges: bilibili.Ranges = ()) -> bilibili.Inspection:
    item = _require(owner, url)
    if ranges:
        bilibili.validate_ranges(ranges, item.duration)
    result = bilibili.Inspection(audio="available" if item.has_audio else "unavailable")
    for track in item.tracks:
        text, invalid = await _captions(item, track, ranges)
        if text:
            captions = bilibili.CaptionTrack(track.id, "内置 · " + track.language, False, text)
            result.add(captions, invalid, item.duration, ranges)
    return result


async def resolve(
    url: str, *, owner: str, source: str = "auto", ranges: bilibili.Ranges = (),
) -> bilibili.Video:
    item = _require(owner, url)
    bilibili.validate_ranges(ranges, item.duration)
    if source != "asr":
        for track in item.tracks:
            if source in ("auto", track.id):
                text, _ = await _captions(item, track, ranges)
                if text:
                    return bilibili.Video(item.title, url, item.duration, transcript=text)
        if source != "auto":
            raise bilibili.VideoError("所选内置字幕在当前范围内没有可用内容，请调整范围或选择语音转写。")
    if not item.has_audio:
        raise bilibili.VideoError("文件没有音轨，请选择可用的内置文本字幕。")
    return bilibili.Video(item.title, url, item.duration, audio_url=url)


def _filename(encoded: str) -> tuple[str, str]:
    try:
        name = unquote(encoded, errors="strict").strip()
        name.encode("utf-8")
    except UnicodeError:
        raise HTTPException(422, "文件名无效。") from None
    if not 1 <= len(name) <= 255 or re.search(r"[/\\:\x00-\x1f\x7f]", name):
        raise HTTPException(422, "请仅提交文件名，不要包含路径。")
    extension = Path(name).suffix.lower()
    if extension not in _FORMATS:
        raise HTTPException(422, "请选择支持的音视频格式。")
    return Path(name).stem[:200], extension


async def _receive(request: Request, file: Path, owner: str) -> tuple[int, str]:
    length = request.headers.get("content-length")
    if length and (not length.isascii() or not length.isdecimal() or len(length) > 12):
        raise HTTPException(400, "文件长度无效。")
    if length and int(length) > _MAX_SIZE:
        raise HTTPException(413, "单个音视频文件不能超过 1 GiB。")
    size = 0
    digest = sha256(owner.encode() + b"\x00")
    create_private_file(file, b"")
    with file.open("wb") as handle:
        async for chunk in request.stream():
            size += len(chunk)
            if size > _MAX_SIZE:
                raise HTTPException(413, "单个音视频文件不能超过 1 GiB。")
            if chunk:
                await run_in_threadpool(handle.write, chunk)
                digest.update(chunk)
    if not size or (length is not None and int(length) != size):
        raise HTTPException(422, "文件为空或上传不完整，请重新选择。")
    return size, _PREFIX + digest.hexdigest()


@router.post("", status_code=201)
async def upload(
    request: Request, x_file_name: str = Header(max_length=3072), x_expected_account: str = Header(),
    owner: str = Depends(require_user),
) -> dict:
    title, ext = _filename(x_file_name)
    return await _stage(request, owner, title, ext)


class Direct(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    url: str = Field(min_length=1, max_length=2048, repr=False)


@router.post("/direct", status_code=201)
async def direct(
    payload: Direct, request: Request, x_expected_account: str = Header(), owner: str = Depends(require_user),
) -> dict:
    try:
        link = media_http.validate_direct(payload.url)
    except ValueError:
        raise HTTPException(422, "请输入无查询参数的公开 HTTPS 音视频直链。") from None
    title, ext = _filename(link.rsplit("/", 1)[-1])
    return await _stage(request, owner, title, ext, link=link)


def _fingerprint(file: Path, owner: str) -> tuple[int, str]:
    digest = sha256(owner.encode() + b"\x00")
    with file.open("rb") as data:
        while chunk := data.read(128 * 1024):
            digest.update(chunk)
    return file.stat().st_size, _PREFIX + digest.hexdigest()


async def _stage(request: Request, owner: str, title: str, ext: str, *, link: str | None = None) -> dict:
    async def connected(_received: int, _total: int | None) -> None:
        if await request.is_disconnected():
            raise ClientDisconnect

    file = _root() / f"upload-{uuid4().hex}{ext}"
    with _lock:
        _cleanup()
        if len(_files) + len(_uploads) >= 12 or (
            sum(m.owner == owner for m in _files.values()) + list(_uploads.values()).count(owner) >= 4
        ):
            raise HTTPException(429, "临时文件过多，请先移除不用的文件或等待过期。")
        _uploads[file] = owner
    try:
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if file.parent.is_symlink():
            raise HTTPException(503, "临时目录不可用。")
        async with asyncio.timeout(900):
            if link:
                await media_http.download_direct(link, file, on_progress=connected)
                size, url = await run_in_threadpool(_fingerprint, file, owner)
            else:
                size, url = await _receive(request, file, owner)
        duration, audio, tracks = await _probe(file)
        if await request.is_disconnected():
            raise HTTPException(400, "上传已中断，请重新选择。")
        with _lock:
            old = _files.get(url)
            if old and old.job:
                raise HTTPException(409, "相同文件已有任务正在处理。")
            if old:
                _discard(old.file)
            _files[url] = _Media(owner, file, title, size, duration, audio, tracks, monotonic() + _TTL)
            del _uploads[file]
        return dict(url=url, title=title, size=size, duration=duration, has_audio=audio, has_subtitles=bool(tracks))
    except (TimeoutError, ClientDisconnect):
        raise HTTPException(400, "上传中断或超时，请重新选择文件。") from None
    except OSError:
        raise HTTPException(503, "临时文件写入失败，请检查本机磁盘空间。") from None
    except bilibili.VideoError as exc:
        raise HTTPException(422, str(exc)) from None
    finally:
        with _lock:
            if _uploads.pop(file, None) is not None:
                _discard(file)


class Discard(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    url: str = Field(pattern=r"^local-media://[0-9a-f]{64}$")


@router.delete("", status_code=204)
def discard(payload: Discard, x_expected_account: str = Header(), owner: str = Depends(require_user)) -> Response:
    release(owner, payload.url)
    return Response(status_code=204)
