"""Resolve one public Bilibili video part to timed captions or an AAC audio stream."""

import asyncio
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field
import json
import re
from urllib.parse import parse_qs, urlsplit

import httpx

MAX_TRANSCRIPT_CHARS = 240_000
HEADERS = {"User-Agent": "InspirationNotes/0.1", "Referer": "https://www.bilibili.com/"}
_API = "https://api.bilibili.com/x/"
_VIDEO = "https://www.bilibili.com/video/"
_SHORT = "https://b23.tv/"
_HOSTS = {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}
_BVID = r"BV[A-Za-z0-9]{10}"
_VIDEO_PATH = re.compile(rf"/video/({_BVID}|av[1-9][0-9]{{0,19}})/?")
_AUDIO = re.compile(r"https://(?:[a-z0-9-]+\.)+bilivideo\.(?:cn|com)(?::443)?/", re.I | re.ASCII)
_SUBTITLE = re.compile(r"https://(?:aisubtitle\.hdslb\.com|subtitle\.(?:bilibili|hdslb)\.com)/")
_UNSAFE = re.compile(r"[\s\x00-\x1f\x7f\\]")
_BAD_LINK = "请粘贴有效的 B 站视频链接或 b23.tv 短链接。"
_INVALID = "未能读取 B 站视频信息，请检查链接或稍后重试。"
_RESTRICTED = "B 站暂时限制访问，请稍后重试或手动导入字幕。"
_UNAVAILABLE = "视频不存在或无法公开播放，请检查链接或手动导入字幕。"


class VideoError(Exception):
    """Safe to show in the UI. Never include upstream errors or signed URLs."""


class ConnectionFailure(VideoError):
    """Only connectivity failures allow a preview from local history."""


class _Unavailable(VideoError):
    """A resource may be unavailable to guests while the audio is public."""


@dataclass(frozen=True)
class Video:
    title: str
    url: str
    duration: int
    transcript: str = field(default="", repr=False)
    audio_url: str = field(default="", repr=False)


@dataclass(frozen=True)
class Part:
    part: int
    title: str
    duration: int
    url: str


@dataclass(frozen=True)
class Metadata:
    """Only displayable video fields. Do not retain the raw upstream response."""
    title: str
    author: str
    cover: str
    parts: tuple[Part, ...]
    av_url: str = ""


def validate_url(url: str) -> str:
    """Rebuild a URL from the allowed host, identifier and optional part number only."""
    if not isinstance(url, str) or len(url) > 2048 or _UNSAFE.search(url.strip()):
        raise ValueError(_BAD_LINK)
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        raise ValueError(_BAD_LINK) from None
    if parsed.scheme not in ("https", "http"):
        raise ValueError(_BAD_LINK)
    host = parsed.netloc.lower()
    video = _VIDEO_PATH.fullmatch(parsed.path)
    if host in _HOSTS and video:
        base = f"{_VIDEO}{video[1]}/"
    elif host == "b23.tv" and re.fullmatch(r"/[a-zA-Z0-9]{1,32}/?", parsed.path):
        base = _SHORT + parsed.path.strip("/")
    else:
        raise ValueError(_BAD_LINK)
    parts = parse_qs(parsed.query, keep_blank_values=True).get("p")
    if not parts:
        return base
    if len(parts) != 1 or not re.fullmatch(r"[1-9][0-9]{0,5}", parts[0]):
        raise ValueError("请检查 B 站链接中的分 P 编号。")
    return f"{base}?p={parts[0]}"


def is_audio_url(url: str) -> bool:
    """Only direct HTTPS URLs on Bilibili's audio CDN, without credentials or custom ports."""
    return isinstance(url, str) and bool(_AUDIO.match(url)) and not _UNSAFE.search(url) and "#" not in url


async def _get(client: httpx.AsyncBaseTransport, url: str, **params) -> httpx.Response:
    # A direct transport does not follow redirects, persist cookies or log signed URLs.
    request = httpx.Request(
        "GET", url, params=params or None, headers={**HEADERS, "Accept-Encoding": "identity"},
        extensions={"timeout": httpx.Timeout(12, connect=5).as_dict()},
    )
    return await client.handle_async_request(request)


async def _expand(client: httpx.AsyncBaseTransport, url: str) -> str:
    short, _, query = url.partition("?")
    async with aclosing(await _get(client, short)) as response:
        if response.has_redirect_location:
            try:
                location = validate_url(response.headers.get("location", ""))
            except ValueError:
                location = ""
            if location.startswith(_VIDEO):
                return location.partition("?")[0] + "?" + query if query else location
    raise VideoError("无法解析 B 站短链接，请粘贴视频详情页的完整链接。")


async def _json(client: httpx.AsyncBaseTransport, url: str, **params) -> dict:
    async with aclosing(await _get(client, url, **params)) as response:
        if response.status_code in (412, 429):
            raise VideoError(_RESTRICTED)
        if response.status_code in (401, 403, 404):
            raise _Unavailable(_UNAVAILABLE)
        if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
            raise VideoError(_INVALID)
        content = bytearray()
        async for block in response.aiter_bytes():
            if len(content) + len(block) > 2 * 1024 * 1024:
                raise VideoError("B 站返回的内容过大，请分段导入字幕。")
            content.extend(block)
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError
    return data


async def _api(client: httpx.AsyncBaseTransport, endpoint: str, **params) -> dict:
    result = await _json(client, _API + endpoint, **params)
    code = result.get("code")
    if code in (-352, -412, -509, -799):
        raise VideoError(_RESTRICTED)
    if code in (-101, -403, -404, 62002, 62004):
        raise _Unavailable(_UNAVAILABLE)
    if code != 0 or not isinstance(result.get("data"), dict):
        raise VideoError(_INVALID)
    return result["data"]


def _transcript(track: dict, duration: int) -> str:
    cues = track.get("body")
    if not isinstance(cues, list):
        return ""
    lines = []
    length = 0
    for cue in cues:
        if not isinstance(cue, dict) or not isinstance(cue.get("content"), str):
            return ""
        text = " ".join(cue["content"].split())
        if not text:
            continue
        start = cue.get("from")
        if type(start) not in (float, int) or not 0 <= start <= duration:
            return ""
        minutes, seconds = divmod(int(start), 60)
        hours, minutes = divmod(minutes, 60)
        line = f"[{hours:02}:{minutes:02}:{seconds:02}] {text}"
        length += len(line) + bool(lines)
        if length > MAX_TRANSCRIPT_CHARS:
            raise VideoError(f"视频字幕超过 {MAX_TRANSCRIPT_CHARS:,} 字符，请分段导入字幕。")
        line.encode("utf-8")
        lines.append(line)
    return "\n".join(lines)


async def _captions(client: httpx.AsyncBaseTransport, video: dict, cid: int, duration: int) -> str:
    try:
        player = await _api(client, "player/v2", bvid=video["bvid"], cid=cid)
    except _Unavailable:
        return ""
    subtitle = player.get("subtitle") or {}
    if player.get("cid", cid) != cid or subtitle.get("need_login_subtitle"):
        return ""
    entries = subtitle.get("subtitles")
    # The view API may expose captions for the default part only.
    if not entries and video.get("cid") == cid:
        entries = (video.get("subtitle") or {}).get("list")
    tracks = []
    for track in entries or []:
        if not isinstance(track, dict) or not isinstance(track.get("subtitle_url"), str):
            continue
        url = track["subtitle_url"]
        if url.startswith("//"):
            url = "https:" + url
        if not _SUBTITLE.match(url) or _UNSAFE.search(url):
            continue
        language = str(track.get("lan", "")).lower()
        chinese = language.removeprefix("ai-").startswith("zh")
        automatic = language.startswith("ai-") or bool(track.get("ai_type"))
        tracks.append((not chinese, automatic, url))
    for _, _, url in sorted(tracks)[:3]:
        try:
            text = _transcript(await _json(client, url), duration)
        except (_Unavailable, httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError):
            continue
        if text:
            return text
    return ""


def _audio_url(playback: dict, duration: int) -> str:
    if playback.get("is_preview") or playback.get("is_drm"):
        raise VideoError(_UNAVAILABLE)
    if playback.get("timelength", duration * 1000) < (duration - 2) * 1000:
        raise VideoError("B 站仅返回部分音频，请手动导入完整字幕。")
    dash = playback.get("dash")
    candidates = []
    for track in (dash.get("audio") if isinstance(dash, dict) else None) or []:
        if not isinstance(track, dict) or not str(track.get("codecs", "mp4a")).startswith("mp4a"):
            continue
        bandwidth = track.get("bandwidth")
        backups = track.get("backupUrl") or track.get("backup_url") or []
        for url in [track.get("baseUrl") or track.get("base_url"), *backups]:
            if is_audio_url(url):
                candidates.append((bandwidth if type(bandwidth) is int else 10**9, url))
    if not candidates:
        raise VideoError("未找到可用的公开字幕或音频，请手动导入字幕。")
    # Prefer the smallest AAC stream for speech recognition. Preserve CDN order on ties.
    return min(candidates, key=lambda pair: pair[0])[1]


async def resolve_part(client: httpx.AsyncBaseTransport, url: str) -> tuple[dict, int, int, str, str]:
    """Look up a validated video URL without fetching captions or audio."""
    if url.startswith(_SHORT):
        url = await _expand(client, url)
    path, _, query = url.partition("?")
    video_id = path.removeprefix(_VIDEO).rstrip("/")
    part = int(query.removeprefix("p=")) if query else 1
    params = {"aid": video_id[2:]} if video_id.startswith("av") else {"bvid": video_id}
    video = await _api(client, "web-interface/view", **params)
    bvid = video.get("bvid")
    if not isinstance(bvid, str) or not re.fullmatch(_BVID, bvid):
        raise VideoError(_INVALID)
    if any(str(video.get(key)) != value for key, value in params.items()):
        raise VideoError(_INVALID)
    rights = video.get("rights") or {}
    if any(rights.get(k) for k in ("pay", "ugc_pay", "ugc_pay_preview", "arc_pay")):
        raise VideoError(_UNAVAILABLE)
    pages = video.get("pages") or [video]
    page = next((p for i, p in enumerate(pages, 1) if p.get("page", i) == part), None)
    if page is None:
        raise VideoError("未找到指定的分 P，请检查视频链接中的 p 参数。")
    cid, duration = page.get("cid"), page.get("duration")
    if type(cid) is not int or cid <= 0 or type(duration) is not int or duration <= 0:
        raise VideoError(_INVALID)
    title = " ".join(video["title"].split()) or bvid
    if len(pages) > 1:
        title = f"{title} · P{part} {' '.join(page.get('part', '').split())}".rstrip()
    title.encode("utf-8")
    canonical = f"{_VIDEO}{bvid}/" + (f"?p={part}" if query else "")
    return video, cid, duration, title, canonical


async def _resolve(client: httpx.AsyncBaseTransport, url: str) -> Video:
    video, cid, duration, title, canonical = await resolve_part(client, url)
    # Previews still list long parts so the user can choose a shorter one.
    if duration > 7200:
        raise VideoError("该视频分 P 超过 2 小时，请选择较短的分 P 或分段导入字幕。")
    transcript = await _captions(client, video, cid, duration)
    if transcript:
        return Video(title, canonical, duration, transcript=transcript)
    playback = await _api(client, "player/playurl", bvid=video["bvid"], cid=cid, qn=16, fnval=16)
    return Video(title, canonical, duration, audio_url=_audio_url(playback, duration))


@asynccontextmanager
async def _transport(timeout: int):
    try:
        async with asyncio.timeout(timeout), httpx.AsyncHTTPTransport(trust_env=False) as client:
            yield client
    except (httpx.TimeoutException, TimeoutError):
        raise ConnectionFailure("连接 B 站超时，请稍后重试。") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise ConnectionFailure("未能连接 B 站，请检查网络后重试。") from None
    except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
        raise VideoError(_INVALID) from None


async def resolve(url: str) -> Video:
    try:
        clean = validate_url(url)
    except ValueError as exc:
        raise VideoError(str(exc)) from None
    async with _transport(40) as client:
        return await _resolve(client, clean)


def _cover(value: object) -> str:
    # Return a direct image on the public cover CDN only, dropping query tokens and transformations.
    if not isinstance(value, str) or _UNSAFE.search(value):
        return ""
    image = value.partition("?")[0].partition("@")[0]
    match = re.fullmatch(r"(?:https?:)?//(i[0-9]\.hdslb\.com/bfs/[a-zA-Z0-9_/-]+\.(?:jpe?g|png|webp|avif))", image)
    return "https://" + match[1] if match else ""


def _label(value: object) -> str:
    text = " ".join(value.split())[:300] if isinstance(value, str) else ""
    text.encode("utf-8")
    return text


async def metadata(url: str) -> tuple[Metadata, int]:
    """Fetch only the public view endpoint and an optional short link redirect."""
    async with _transport(8) as client:
        data, _, _, _, canonical = await resolve_part(client, validate_url(url))
        base, _, query = canonical.partition("?")
        selected = int(query.removeprefix("p=")) if query else 1
        title = _label(data["title"]) or data["bvid"]
        author = _label((data.get("owner") or {}).get("name"))
        parts = {}
        for i, page in enumerate(data.get("pages") or [data], 1):
            number, duration, cid = page.get("page", i), page.get("duration"), page.get("cid")
            if (type(number) is not int or not 1 <= number <= 999999 or number in parts
                    or type(duration) is not int or duration <= 0 or type(cid) is not int or cid <= 0):
                continue
            link = base if number == 1 else f"{base}?p={number}"
            parts[number] = Part(number, _label(page.get("part")) or title, duration, link)
        if selected not in parts:
            raise VideoError(_INVALID)
        aid = str(data.get("aid"))
        av = f"{_VIDEO}av{aid}/" if re.fullmatch(r"[1-9][0-9]{0,19}", aid) else ""
        return Metadata(title, author, _cover(data.get("pic")), tuple(parts.values()), av), selected
