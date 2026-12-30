"""Transcribe audio using the chosen Bailian or compatible timestamp service."""

import asyncio
import base64
from collections.abc import Awaitable, Callable
from contextlib import aclosing
import csv
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import httpx
import imageio_ffmpeg

from app import bilibili, local_media, model_http, platforms
from app.user_models import DEFAULT_ASR_MODEL

_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
_TIMED_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
_STANDARD = "qwen3-asr-flash"
_MAX_DOWNLOAD = 256 * 1024 * 1024
_MAX_SECONDS = 7200
_SEGMENT_SECONDS = 180
_INVALID_AUDIO = "无法处理该视频的音轨，请重新解析或手动导入文字稿。"
_INVALID_RESPONSE = "百炼未返回完整的语音识别结果，请稍后重试。"
_STALE_AUDIO = "视频音轨或转写方式与断点不匹配，请重新生成。"


class SpeechError(Exception):
    """Safe to display without exposing the signed URL, audio or API response."""


@dataclass(frozen=True)
class _Segment:
    path: Path
    start_ms: int
    end_ms: int

    def fingerprint(self, model: str) -> str:
        digest = sha256(f"{model}:{self.start_ms}:{self.end_ms}:".encode())
        digest.update(self.path.read_bytes())
        return digest.hexdigest()


DownloadProgress = Callable[[int, int | None], Awaitable[None]]
StageProgress = Callable[[str, int, int | None], Awaitable[None]]


async def _download(transport: httpx.AsyncBaseTransport, url: str, path: Path, on_progress: DownloadProgress | None = None) -> None:
    if not bilibili.is_audio_url(url):
        raise SpeechError("视频音轨地址不受支持，请重新解析。")
    request = httpx.Request(
        "GET", url, headers={**bilibili.HEADERS, "Accept-Encoding": "identity"},
        extensions={"timeout": httpx.Timeout(30, connect=10).as_dict()},
    )
    too_large = "视频音轨超过 256 MB，请选择较短的视频。"
    async with asyncio.timeout(300), aclosing(await transport.handle_async_request(request)) as response:
        if response.status_code != 200 or "content-range" in response.headers:
            raise SpeechError("无法下载视频音轨，请重新解析或手动导入文字稿。")
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise SpeechError(_INVALID_AUDIO)
        size = response.headers.get("content-length")
        if size is not None and int(size) > _MAX_DOWNLOAD:
            raise SpeechError(too_large)
        received = 0
        with path.open("xb") as output:
            async for chunk in response.aiter_bytes(128 * 1024):
                received += len(chunk)
                if received > _MAX_DOWNLOAD:
                    raise SpeechError(too_large)
                output.write(chunk)
                if on_progress:
                    await on_progress(received, int(size) if size else None)
        if not received or (size is not None and received != int(size)):
            raise SpeechError(_INVALID_AUDIO)


async def _split(source: Path, ranges: bilibili.Ranges = (), *, destination: Path | None = None,
                 demuxer: str = "mov") -> list[_Segment]:
    # Force a known demuxer. Never pass a URL to ffmpeg or accept playlists.
    folder = destination or source.parent
    # Rebuild timestamps from samples to bound the output even for broken timestamps.
    command = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror",
        "-max_alloc", "67108864", "-protocol_whitelist", "file", "-f", demuxer, "-i",
        str(source.resolve()) if destination else source.name,
    ]
    # Decode once. Give each interval a separate output so no ASR chunk spans a gap.
    # Filtering by sample time also works for fragmented MP4s without a seek index.
    spans = ranges or ((0, _MAX_SECONDS + 1),)
    for i, (start, end) in enumerate(spans):
        audio_filter = "asetpts=N/SR/TB"
        if ranges:
            audio_filter += f",atrim=start={start}:end={end},asetpts=N/SR/TB"
        command.extend([
            "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
            "-af", audio_filter, "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k",
            "-t", str(end - start), "-f", "segment", "-segment_time", str(_SEGMENT_SECONDS),
            "-segment_list", f"segments-{i}.csv", "-segment_list_type", "csv", "-reset_timestamps", "1",
            f"part-{i}-%04d.mp3",
        ])
    # Windows selector event loops (uvicorn --reload) do not support asyncio subprocesses.
    with subprocess.Popen(
        command, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        try:
            async with asyncio.timeout(180):
                while process.poll() is None:
                    await asyncio.sleep(0.1)
        finally:
            if process.poll() is None:
                process.kill()
        if process.returncode:
            raise SpeechError(_INVALID_AUDIO)
    if destination is None:
        source.unlink()
    segments = []
    for i, (start, end) in enumerate(spans):
        segments.extend(_read_segments(folder, i, start, end, clip=bool(ranges)))
    return segments


def _read_segments(folder: Path, index: int, offset: int, end_time: int, *, clip: bool) -> list[_Segment]:
    parts = sorted(folder.glob(f"part-{index}-*.mp3"))
    # MP3 encoder padding alone can create one extra fragment at an exact boundary.
    if len(parts) > 1 and parts[-1].stat().st_size < 1536:
        parts.pop()
    if len(parts) * _SEGMENT_SECONDS > _MAX_SECONDS:
        raise SpeechError("音轨超过 2 小时，请选择较短的视频。")
    if not parts or any(not 0 < part.stat().st_size <= 2_000_000 for part in parts):
        raise SpeechError(_INVALID_AUDIO)
    # MP3 frames do not necessarily align with the requested cut points.
    # Only read the times. Never treat the manifest as a source of paths.
    segments = []
    try:
        with (folder / f"segments-{index}.csv").open(encoding="utf-8", newline="") as manifest:
            rows = csv.reader(manifest)
            for part in parts:
                name, start, end = next(rows)
                begin_ms, end_ms = round(float(start) * 1000), round(float(end) * 1000)
                if name != part.name or not 0 <= begin_ms < end_ms <= (_MAX_SECONDS + 1) * 1000:
                    raise SpeechError(_INVALID_AUDIO)
                if clip:
                    # Disregard the encoder's trailing padding when validating ASR timestamps.
                    end_ms = min(end_ms, (end_time - offset) * 1000)
                    if begin_ms >= end_ms:
                        raise SpeechError(_INVALID_AUDIO)
                segments.append(_Segment(part, offset * 1000 + begin_ms, offset * 1000 + end_ms))
    except (StopIteration, ValueError, OverflowError, csv.Error):
        raise SpeechError(_INVALID_AUDIO) from None
    # Source durations can round up to a whole second. For a short clip a full
    # second of tolerance could send nothing but the AAC/MP3 padding to ASR.
    tolerance_ms = min(1000, (end_time - offset) * 250)
    if clip and segments[-1].end_ms < end_time * 1000 - tolerance_ms:
        raise SpeechError("视频音轨未覆盖所选时间区间，请检查时间范围后重试。")
    return segments


def _cue(start_ms: int, text: str) -> str:
    hours, rest = divmod(start_ms // 1000, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"[{hours:02}:{minutes:02}:{seconds:02}] {text}"


def _timed_text(output: dict, segment: _Segment) -> str:
    # Qwen-Audio-ASR with diarization supplies the full list in output.sentences.
    # output.sentence on its own can be only the final sentence of a long recording.
    sentences = output.get("sentences")
    if sentences is None:
        if output.get("sentence") is None and output.get("text") == "":
            return ""
        sentence = output["sentence"]
        if sentence["text"].strip() != output["text"].strip():
            raise ValueError
        sentences = [sentence]
    if not isinstance(sentences, list):
        raise ValueError
    cues = []
    duration = segment.end_ms - segment.start_ms
    for sentence in sentences:
        start, end = sentence["begin_time"], sentence["end_time"]
        if (sentence["sentence_end"] is not True or type(start) is not int or type(end) is not int
                or not 0 <= start < duration or not start < end <= duration + 1000):
            raise ValueError
        text = " ".join(sentence["text"].split())
        if text:
            cues.append((start, text))
    if not cues and output.get("text", "").strip():
        raise ValueError
    cues.sort(key=lambda cue: cue[0])
    return "\n".join(_cue(segment.start_ms + start, text) for start, text in cues)


async def _compatible(segment: _Segment, base: str, model: str, key: str) -> str:
    """Convert verbose_json segment offsets (seconds) to the same timeline as Bailian."""
    body = bytearray()
    try:
        async with asyncio.timeout(150), model_http.request(base, key, audio=(model, segment.path.read_bytes())) as response:
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > 2 * 1024 * 1024:
                    raise SpeechError("语音转写结果过大。")
                body.extend(chunk)
        result = json.loads(body)
        if result.get("error") or not isinstance(result["segments"], list):
            raise ValueError
        cues = []
        for item in result["segments"]:
            start, end = item["start"], item["end"]
            if type(start) not in (float, int) or type(end) not in (float, int):
                raise ValueError
            start_ms, end_ms = round(start * 1000), round(end * 1000)
            duration = segment.end_ms - segment.start_ms
            if not 0 <= start_ms < duration or not start_ms < end_ms <= duration + 1000:
                raise ValueError
            text = " ".join(item["text"].split())
            if text:
                cues.append((start_ms, text))
        if not cues and result.get("text", "").strip():
            raise ValueError
        cues.sort(key=lambda cue: cue[0])
        transcript = "\n".join(_cue(segment.start_ms + start, text) for start, text in cues)
        if key in transcript:
            raise ValueError
        transcript.encode("utf-8")
        return transcript
    except model_http.ProviderError as exc:
        raise SpeechError(f"个人语音转写失败。{exc}") from None
    except (ValueError, OverflowError, TypeError, AttributeError, KeyError, RecursionError):
        raise SpeechError("个人语音模型未返回有效时间戳，请确认支持 verbose_json 和 segments。") from None


async def _recognize(
    transport: httpx.AsyncBaseTransport, segment: _Segment, key: str, precise: bool, model: str,
) -> str:
    encoded = base64.b64encode(segment.path.read_bytes()).decode("ascii")
    audio = {"type": "input_audio", "input_audio": {"data": f"data:audio/mpeg;base64,{encoded}"}}
    messages = [{"role": "user", "content": [audio]}]
    payload = {
        "model": model,
        "input": {"messages": messages},
        "parameters": {"format": "mp3", "sample_rate": "16000", "speaker_diarization_enabled": True},
    } if precise else {"model": _STANDARD, "stream": False, "messages": messages}
    request = httpx.Request(
        "POST", _TIMED_URL if precise else _URL,
        headers={"Authorization": f"Bearer {key}", "Accept-Encoding": "identity"}, json=payload,
        extensions={"timeout": httpx.Timeout(120, connect=10).as_dict()},
    )
    async with asyncio.timeout(150), aclosing(await transport.handle_async_request(request)) as response:
        if response.status_code in (401, 403):
            raise SpeechError("百炼语音识别鉴权失败，请检查北京地域密钥和模型权限。")
        if response.status_code == 402:
            raise SpeechError("语音识别服务可用额度不足，请检查余额。")
        if response.status_code == 429:
            raise SpeechError("百炼语音识别请求受限，请稍后重试或检查可用额度。")
        if response.status_code != 200:
            if precise:
                raise SpeechError("句级转写失败，请检查百炼语音模型名称和权限。")
            raise SpeechError("百炼语音识别失败，请检查模型权限或稍后重试。")
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise SpeechError(_INVALID_RESPONSE)
        body = bytearray()
        # Detailed responses may include word-level timestamps, which we discard.
        limit = (2048 if precise else 512) * 1024
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > limit:
                raise SpeechError(_INVALID_RESPONSE)
            body.extend(chunk)
    try:
        result = json.loads(body)
        if result.get("code") or result.get("error"):
            raise ValueError
        if precise:
            text = _timed_text(result["output"], segment)
        else:
            [choice] = result["choices"]
            if choice["finish_reason"] != "stop":
                raise ValueError
            content = " ".join(choice["message"]["content"].split())
            text = _cue(segment.start_ms, content) if content else ""
        if key and key in text:
            raise ValueError
        text.encode("utf-8")
        return text
    except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
        raise SpeechError(_INVALID_RESPONSE) from None


async def _prepare(transport: httpx.AsyncBaseTransport, url: str, folder: Path, ranges: bilibili.Ranges,
                   local_path: Path | None, external: bool, on_stage: StageProgress | None) -> list[_Segment]:
    if local_path:
        if on_stage:
            await on_stage("split", 0, None)
        return await _split(local_path, ranges, destination=folder, demuxer=local_media.demuxer(local_path))

    source = folder / "audio.m4s"
    last = 0.0
    pending_size = None

    async def downloaded(received: int, total: int | None) -> None:
        nonlocal last, pending_size
        now = asyncio.get_running_loop().time()
        if on_stage and (now - last >= 1 or received == total):
            await on_stage("download", received, total)
            last = now
            pending_size = None
        else:
            pending_size = (received, total)

    for attempt in range(2):
        try:
            if external:
                await platforms.download(url, source, on_progress=downloaded)
            else:
                await _download(transport, url, source, downloaded)
            break
        except (httpx.TransportError, bilibili.ConnectionFailure, TimeoutError):
            if attempt:
                raise
            source.unlink(missing_ok=True)
            last, pending_size = 0.0, None
            if on_stage:
                await on_stage("retry", 0, None)
            await asyncio.sleep(1)
    if on_stage:
        if pending_size:
            await on_stage("download", *pending_size)
        await on_stage("split", 0, None)
    if external:
        with source.open("rb") as audio:
            if audio.read(4) == b"\x1aE\xdf\xa3":
                return await _split(source, ranges, demuxer="matroska")
    return await _split(source, ranges)


async def transcribe(
    audio_url: str, *, api_key: str, on_progress: Callable[[int, int], Awaitable[None]],
    precise: bool = False, completed: dict[int, str] | None = None,
    on_checkpoint: Callable[[int, str], Awaitable[None]] | None = None,
    model: str = DEFAULT_ASR_MODEL, base_url: str | None = None,
    ranges: bilibili.Ranges = (), local_path: Path | None = None, external: bool = False,
    on_stage: StageProgress | None = None,
    allow_silence: bool = False,
) -> str:
    """Reuse verified segments. Report one-based progress only before new ASR calls."""
    if ranges:
        try:
            bilibili.validate_ranges(ranges, 359999)
        except bilibili.VideoError as exc:
            raise SpeechError(str(exc)) from None
    completed = completed or {}
    fingerprint_model = f"{base_url}/{model}" if base_url else model if precise else _STANDARD
    lines = []
    length = 0
    try:
        with TemporaryDirectory(prefix="inspiration-audio-") as folder:
            # The transport never follows redirects or logs signed URLs via httpx's client logger.
            async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
                parts = await _prepare(transport, audio_url, Path(folder), ranges, local_path, external, on_stage)
                # Reject stale checkpoints before any additional billable calls.
                cached = {}
                for index, entry in completed.items():
                    digest, separator, value = entry.partition("\n")
                    if (not 1 <= index <= len(parts) or not separator
                            or digest != parts[index - 1].fingerprint(fingerprint_model)):
                        raise SpeechError(_STALE_AUDIO)
                    cached[index] = value
                for index, segment in enumerate(parts, 1):
                    if index in cached:
                        text = cached[index]
                    else:
                        await on_progress(index, len(parts))
                        if base_url:
                            text = await _compatible(segment, base_url, model, api_key)
                        else:
                            text = await _recognize(transport, segment, api_key, precise, model)
                        if on_checkpoint and len(text) <= bilibili.MAX_TRANSCRIPT_CHARS:
                            await on_checkpoint(index, segment.fingerprint(fingerprint_model) + "\n" + text)
                    if not text:
                        continue
                    length += len(text) + bool(lines)
                    if length > bilibili.MAX_TRANSCRIPT_CHARS:
                        raise SpeechError(f"转写文字超过 {bilibili.MAX_TRANSCRIPT_CHARS:,} 字符，请选择较短的视频。")
                    lines.append(text)
    except (httpx.TimeoutException, TimeoutError):
        raise SpeechError("处理视频音轨超时，请稍后重试或选择较短的视频。") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise SpeechError("无法获取音轨或连接转写服务，请检查网络后重试。") from None
    except (OSError, RuntimeError):
        raise SpeechError("音轨处理失败，请检查本机 FFmpeg 和临时磁盘空间。") from None
    if not lines and not allow_silence:
        raise SpeechError("没有识别到有效语音，请检查视频内容或手动导入文字稿。")
    return "\n".join(lines)
