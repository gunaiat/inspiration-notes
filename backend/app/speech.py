"""Transcribe a public Bilibili DASH audio track with Beijing Qwen3-ASR-Flash."""

import asyncio
import base64
from collections.abc import Awaitable, Callable
from contextlib import aclosing
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import httpx
import imageio_ffmpeg

from app import bilibili

_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
_MAX_DOWNLOAD = 256 * 1024 * 1024
_MAX_SECONDS = 7200
_SEGMENT_SECONDS = 180
_INVALID_AUDIO = "无法处理该视频的音轨，请重新解析或手动导入文字稿。"
_INVALID_RESPONSE = "百炼未返回完整的语音识别结果，请稍后重试。"


class SpeechError(Exception):
    """Safe to display without exposing the signed URL, audio or API response."""


async def _download(transport: httpx.AsyncBaseTransport, url: str, path: Path) -> None:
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
        if not received or (size is not None and received != int(size)):
            raise SpeechError(_INVALID_AUDIO)


async def _split(source: Path) -> list[Path]:
    # Force a local MP4 demuxer. Never pass a URL to ffmpeg or accept playlists.
    # Rebuild timestamps from samples to bound the output even for broken timestamps.
    command = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror",
        "-max_alloc", "67108864", "-protocol_whitelist", "file", "-f", "mov", "-i", source.name,
        "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
        "-af", "asetpts=N/SR/TB", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k",
        "-t", str(_MAX_SECONDS + 1), "-f", "segment", "-segment_time", str(_SEGMENT_SECONDS),
        "-reset_timestamps", "1", "part-%04d.mp3",
    ]
    # Windows selector event loops (uvicorn --reload) do not support asyncio subprocesses.
    with subprocess.Popen(
        command, cwd=source.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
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
    source.unlink()
    parts = sorted(source.parent.glob("part-*.mp3"))
    # MP3 encoder padding alone can create one extra fragment at an exact boundary.
    if len(parts) > 1 and parts[-1].stat().st_size < 1536:
        parts.pop()
    if len(parts) * _SEGMENT_SECONDS > _MAX_SECONDS:
        raise SpeechError("音轨超过 2 小时，请选择较短的视频。")
    if not parts or any(not 0 < part.stat().st_size <= 2_000_000 for part in parts):
        raise SpeechError(_INVALID_AUDIO)
    return parts


async def _recognize(transport: httpx.AsyncBaseTransport, path: Path, key: str) -> str:
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    audio = {"type": "input_audio", "input_audio": {"data": f"data:audio/mpeg;base64,{encoded}"}}
    request = httpx.Request(
        "POST", _URL, headers={"Authorization": f"Bearer {key}", "Accept-Encoding": "identity"},
        json={
            "model": "qwen3-asr-flash", "stream": False,
            "messages": [{"role": "user", "content": [audio]}],
        },
        extensions={"timeout": httpx.Timeout(120, connect=10).as_dict()},
    )
    async with asyncio.timeout(150), aclosing(await transport.handle_async_request(request)) as response:
        if response.status_code in (401, 403):
            raise SpeechError("百炼语音识别鉴权失败，请检查北京地域密钥和模型权限。")
        if response.status_code == 429:
            raise SpeechError("百炼语音识别请求受限，请稍后重试或检查可用额度。")
        if response.status_code != 200:
            raise SpeechError("百炼语音识别失败，请检查模型权限或稍后重试。")
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise SpeechError(_INVALID_RESPONSE)
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > 512 * 1024:
                raise SpeechError(_INVALID_RESPONSE)
            body.extend(chunk)
    try:
        [choice] = json.loads(body)["choices"]
        text = choice["message"]["content"]
        if choice["finish_reason"] != "stop" or not isinstance(text, str):
            raise ValueError
        text.encode("utf-8")
        return text.strip()
    except (KeyError, ValueError, TypeError, RecursionError):
        raise SpeechError(_INVALID_RESPONSE) from None


async def transcribe(
    audio_url: str, *, api_key: str, on_progress: Callable[[int, int], Awaitable[None]]
) -> str:
    """Report one-based progress and return approximate segment start times."""
    lines = []
    length = 0
    try:
        with TemporaryDirectory(prefix="inspiration-audio-") as folder:
            source = Path(folder) / "audio.m4s"
            # The transport never follows redirects or logs signed URLs via httpx's client logger.
            async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
                await _download(transport, audio_url, source)
                parts = await _split(source)
                for index, path in enumerate(parts):
                    await on_progress(index + 1, len(parts))
                    text = await _recognize(transport, path, api_key)
                    if not text:
                        continue
                    hours, rest = divmod(index * _SEGMENT_SECONDS, 3600)
                    minutes, seconds = divmod(rest, 60)
                    line = f"[{hours:02}:{minutes:02}:{seconds:02}] {text}"
                    length += len(line) + bool(lines)
                    if length > bilibili.MAX_TRANSCRIPT_CHARS:
                        raise SpeechError(f"转写文字超过 {bilibili.MAX_TRANSCRIPT_CHARS:,} 字符，请选择较短的视频。")
                    lines.append(line)
    except (httpx.TimeoutException, TimeoutError):
        raise SpeechError("处理视频音轨超时，请稍后重试或选择较短的视频。") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise SpeechError("无法获取音轨或连接百炼，请检查网络后重试。") from None
    except (OSError, RuntimeError):
        raise SpeechError("音轨处理失败，请检查本机 FFmpeg 和临时磁盘空间。") from None
    if not lines:
        raise SpeechError("没有识别到有效语音，请检查视频内容或手动导入文字稿。")
    return "\n".join(lines)
