"""Resolve one public Bilibili video part to timed captions or an AAC audio stream."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import json
import re
from urllib.parse import parse_qs, urlsplit

import httpx

MAX_TRANSCRIPT_CHARS = 240_000
_MAX_TRACKS = 8
Ranges = tuple[tuple[int, int], ...]
_CUE = re.compile(r"^\[([0-9]{2}):([0-5][0-9]):([0-5][0-9])\]")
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


class AccessRestricted(VideoError):
    """An explicit visitor, rights, or rate limit rather than a transport error."""


class _Unavailable(VideoError):
    """A resource may be unavailable to guests while the audio is public."""


class _GuestRestriction(_Unavailable, AccessRestricted):
    """Login can be required for just one caption track."""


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
class CaptionTrack:
    """Only the public identifier, language and a short sample may leave the resolver."""
    id: str
    language: str
    automatic: bool
    sample: str = field(repr=False)


@dataclass
class Inspection:
    """Only keep small display samples and aggregate diagnostics, never media URLs."""
    tracks: list[CaptionTrack] = field(default_factory=list)
    quality: dict[str, dict] = field(default_factory=dict)
    audio: str = "unknown"
    failure: VideoError | None = None

    def add(self, track: CaptionTrack, invalid: int, duration: int, ranges: Ranges) -> None:
        from app import subtitle_quality

        quality = subtitle_quality.analyze(track.sample, duration, ranges)
        if not quality["count"]:
            return
        quality["out_of_bounds"] += invalid
        self.quality[track.id] = quality
        sample = "\n".join(line[:200] for line in track.sample.splitlines()[:6])
        self.tracks.append(CaptionTrack(track.id, track.language, track.automatic, sample))

    def mark_partial(self) -> None:
        # A batch check of just one track cannot rule out the remaining tracks.
        if not self.tracks and self.audio != "available":
            self.audio = "unknown"
            self.failure = VideoError("首选字幕未读取到内容，其他字幕轨尚未检测。")


@dataclass(frozen=True)
class _Track:
    id: str
    language: str
    automatic: bool
    url: str = field(repr=False)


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


async def _json(client: httpx.AsyncBaseTransport, url: str, *, limit: int = 2 * 1024 * 1024, **params) -> dict:
    async with aclosing(await _get(client, url, **params)) as response:
        if response.status_code in (412, 429):
            raise AccessRestricted(_RESTRICTED)
        if response.status_code in (401, 403):
            raise _GuestRestriction(_UNAVAILABLE)
        if response.status_code == 404:
            raise _Unavailable(_UNAVAILABLE)
        if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
            raise VideoError(_INVALID)
        content = bytearray()
        async for block in response.aiter_bytes():
            if len(content) + len(block) > limit:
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
        raise AccessRestricted(_RESTRICTED)
    if code in (-101, -403):
        raise _GuestRestriction(_UNAVAILABLE)
    if code in (-404, 62002, 62004):
        raise _Unavailable(_UNAVAILABLE)
    if code != 0 or not isinstance(result.get("data"), dict):
        raise VideoError(_INVALID)
    return result["data"]


def validate_ranges(ranges: Ranges, duration: int) -> None:
    """Use ordered, disjoint half-open intervals in seconds on the source timeline."""
    if len(ranges) > 10:
        raise VideoError("最多选择 10 个时间区间。")
    previous = total = 0
    for start, end in ranges:
        if type(start) is not int or type(end) is not int or not previous <= start < end <= min(duration, 359999):
            raise VideoError("请检查时间区间，确保按顺序排列、没有重叠且在视频时长内。")
        previous = end
        total += end - start
    if (total if ranges else duration) > 7200:
        raise VideoError("单次生成最长 2 小时，请选择较短的时间区间或分 P。")


def _selected(second: int, ranges: Ranges) -> bool:
    return not ranges or any(start <= second < end for start, end in ranges)


def slice_transcript(text: str, ranges: Ranges) -> str:
    """Select by cue start, exactly as for freshly fetched subtitles, without rebasing."""
    if not ranges:
        return text
    lines = []
    selected = False
    for line in text.splitlines():
        match = _CUE.match(line)
        if match:
            h, m, s = map(int, match.groups())
            selected = _selected(3600 * h + 60 * m + s, ranges)
        # Older ASR results can have multiple lines in a single timed cue.
        if selected:
            lines.append(line)
    return "\n".join(lines)


def _transcript(track: dict, duration: int, ranges: Ranges = (), *, preview: bool = False) -> tuple[str, int]:
    cues = track.get("body")
    if not isinstance(cues, list):
        return "", 0
    lines = []
    length = invalid = 0
    for cue in cues:
        if not isinstance(cue, dict) or not isinstance(cue.get("content"), str):
            invalid += 1
            continue
        text = " ".join(cue["content"].split())
        if not text:
            continue
        start = cue.get("from")
        if type(start) not in (float, int) or not 0 <= start < duration:
            invalid += 1
            continue
        if not _selected(int(start), ranges):
            continue
        minutes, seconds = divmod(int(start), 60)
        hours, minutes = divmod(minutes, 60)
        line = f"[{hours:02}:{minutes:02}:{seconds:02}] {text}"
        if preview:
            lines.append(line[:200])
            if len(lines) == 6:
                break
            continue
        length += len(line) + bool(lines)
        if length > MAX_TRANSCRIPT_CHARS:
            raise VideoError(f"视频字幕超过 {MAX_TRANSCRIPT_CHARS:,} 字符，请分段导入字幕。")
        line.encode("utf-8")
        lines.append(line)
    return "\n".join(lines), invalid


async def _tracks(
    client: httpx.AsyncBaseTransport, video: dict, cid: int, *, inspection: Inspection | None = None,
) -> list[_Track]:
    try:
        player = await _api(client, "player/v2", bvid=video["bvid"], cid=cid)
    except _Unavailable as exc:
        if inspection and isinstance(exc, AccessRestricted):
            inspection.failure = exc
        return []
    subtitle = player.get("subtitle") or {}
    if inspection and subtitle.get("need_login_subtitle"):
        inspection.failure = AccessRestricted("B 站需要登录才能查看字幕。")
    if player.get("cid", cid) != cid or subtitle.get("need_login_subtitle"):
        return []
    entries = subtitle.get("subtitles")
    # The view API may expose captions for the default part only.
    if not entries and video.get("cid") == cid:
        entries = (video.get("subtitle") or {}).get("list")
    tracks = {}
    for track in entries or []:
        if not isinstance(track, dict) or not isinstance(track.get("subtitle_url"), str):
            continue
        url = track["subtitle_url"]
        if url.startswith("//"):
            url = "https:" + url
        if not _SUBTITLE.match(url) or _UNSAFE.search(url):
            continue
        language = str(track.get("lan", "")).lower()[:32]
        chinese = language.removeprefix("ai-").startswith("zh")
        automatic = language.startswith("ai-") or track.get("ai_type") not in (None, 0, "0", "")
        label = _label(track.get("lan_doc")) or language.removeprefix("ai-") or "未标注语言"
        # Never persist or return a signed URL. Its query often changes between preview and use.
        key = track.get("id_str") or track.get("id") or url.partition("?")[0]
        identity = f"{video['bvid']}:{cid}:{language}:{automatic}:{key}"
        track_id = sha256(identity.encode()).hexdigest()[:16]
        tracks[track_id] = (not chinese, _Track(track_id, label[:48], automatic, url))
    return [item for _, item in sorted(tracks.values(), key=lambda t: (t[0], t[1].automatic))]


async def _read_track(
    client: httpx.AsyncBaseTransport, track: _Track, duration: int, ranges: Ranges, *,
    preview: bool = False, inspection: Inspection | None = None,
) -> tuple[str, int]:
    try:
        # A short requested interval may belong to a much longer raw subtitle file.
        data = await _json(client, track.url, limit=(8 if duration > 7200 else 2) * 1024 * 1024)
        text, invalid = _transcript(data, duration, ranges, preview=preview)
        text.encode("utf-8")
        return text, invalid
    except httpx.HTTPError:
        if not preview:
            raise
        return "", 0
    except _GuestRestriction as exc:
        if inspection:
            inspection.failure = exc
        return "", 0
    except (_Unavailable, httpx.InvalidURL, ValueError, RecursionError):
        return "", 0


async def caption_tracks(url: str, *, ranges: Ranges = ()) -> tuple[CaptionTrack, ...]:
    """Probe a bounded set of public tracks. Never request audio or invoke a model."""
    async with _transport(35) as client:
        video, cid, duration, _, _ = await resolve_part(client, validate_url(url))
        if ranges:
            validate_ranges(ranges, duration)
        available = []
        for track in (await _tracks(client, video, cid))[:_MAX_TRACKS]:
            sample, _ = await _read_track(client, track, duration, ranges, preview=True)
            if sample:
                available.append(CaptionTrack(track.id, track.language, track.automatic, sample))
        return tuple(available)


async def _caption_bodies(
    client: httpx.AsyncBaseTransport, tracks: list[_Track], duration: int, ranges: Ranges,
    *, inspection: Inspection | None = None,
) -> AsyncIterator[tuple[_Track, str, int]]:
    failure = None
    found = False
    for track in tracks[:_MAX_TRACKS]:
        try:
            text, invalid = await _read_track(client, track, duration, ranges, inspection=inspection)
        except httpx.HTTPError as exc:
            failure = exc
            continue
        if text:
            found = True
            yield track, text, invalid
    # A transport failure does not establish that subtitles are absent. Try
    # other eligible tracks first, but never start billable ASR on that basis.
    if failure and not found:
        raise failure


async def _captions(
    client: httpx.AsyncBaseTransport, video: dict, cid: int, duration: int, source: str, ranges: Ranges,
) -> str:
    tracks = await _tracks(client, video, cid)
    if source != "auto":
        tracks = [track for track in tracks if track.id == source]
    async for _, text, _ in _caption_bodies(client, tracks, duration, ranges):
        return text
    if source != "auto":
        raise VideoError("所选字幕不可用或在指定区间内没有内容，请重新预览字幕或选择语音转写。")
    return ""


def _audio_url(playback: dict, duration: int) -> str:
    if playback.get("is_preview") or playback.get("is_drm"):
        raise AccessRestricted(_UNAVAILABLE)
    if playback.get("timelength", duration * 1000) < (duration - 2) * 1000:
        raise _Unavailable("B 站仅返回部分音频，请手动导入完整字幕。")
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
        raise _Unavailable("未找到可用的公开字幕或音频，请手动导入字幕。")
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
        raise AccessRestricted(_UNAVAILABLE)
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


async def _resolve(client: httpx.AsyncBaseTransport, url: str, source: str, ranges: Ranges) -> Video:
    video, cid, duration, title, canonical = await resolve_part(client, url)
    validate_ranges(ranges, duration)
    transcript = "" if source == "asr" else await _captions(client, video, cid, duration, source, ranges)
    if transcript:
        return Video(title, canonical, duration, transcript=transcript)
    playback = await _api(client, "player/playurl", bvid=video["bvid"], cid=cid, qn=16, fnval=16)
    return Video(title, canonical, duration, audio_url=_audio_url(playback, duration))


async def inspect_sources(url: str, *, ranges: Ranges = (), preferred_only: bool = False) -> Inspection:
    """Probe public caption bodies and DASH metadata. Never request a media file."""
    result = Inspection()
    try:
        async with _transport(35) as client:
            video, cid, duration, _, _ = await resolve_part(client, validate_url(url))
            if ranges:
                validate_ranges(ranges, duration)
            tracks = await _tracks(client, video, cid, inspection=result)
            candidates = tracks[:1] if preferred_only else tracks
            async for track, text, invalid in _caption_bodies(client, candidates, duration, ranges, inspection=result):
                result.add(CaptionTrack(track.id, track.language, track.automatic, text),
                           invalid, duration, ranges)
            if preferred_only and result.tracks:
                # A batch will use the captions, so skip the optional DASH lookup.
                return result
            try:
                playback = await _api(client, "player/playurl", bvid=video["bvid"], cid=cid, qn=16, fnval=16)
                _audio_url(playback, duration)
                result.audio = "available"
                result.failure = None
            except (AccessRestricted, _Unavailable) as exc:
                result.audio = "unavailable"
                result.failure = result.failure or exc
                if preferred_only and len(tracks) > 1:
                    result.mark_partial()
    except _Unavailable as exc:
        result.audio = "unavailable"
        result.failure = exc
    except VideoError as exc:
        # Failure of an optional audio query must not discard usable subtitles.
        result.failure = exc
    return result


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


async def resolve(url: str, *, source: str = "auto", ranges: Ranges = ()) -> Video:
    try:
        clean = validate_url(url)
    except ValueError as exc:
        raise VideoError(str(exc)) from None
    async with _transport(40) as client:
        return await _resolve(client, clean, source, ranges)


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


def _pages(data: dict, base: str, title: str) -> dict[int, Part]:
    parts = {}
    for i, page in enumerate(data.get("pages") or [data], 1):
        if not isinstance(page, dict):
            continue
        number, duration, cid = page.get("page", i), page.get("duration"), page.get("cid")
        if (type(number) is not int or not 1 <= number <= 999999 or number in parts
                or type(duration) is not int or duration <= 0 or type(cid) is not int or cid <= 0):
            continue
        link = base if number == 1 else f"{base}?p={number}"
        parts[number] = Part(number, _label(page.get("part")) or title, duration, link)
    return parts


def _season_parts(season: dict, current: dict) -> tuple[Part, ...]:
    """Use the public episode order, constructing links only from validated BV and P numbers."""
    lessons = {}
    for section in season.get("sections") or []:
        if not isinstance(section, dict):
            continue
        for episode in section.get("episodes") or []:
            if not isinstance(episode, dict):
                continue
            arc = episode.get("arc") or {}
            if not isinstance(arc, dict):
                continue
            bvid = episode.get("bvid") or arc.get("bvid")
            if not isinstance(bvid, str) or not re.fullmatch(_BVID, bvid):
                continue
            rights = arc.get("rights") or {}
            if not isinstance(rights, dict) or any(rights.get(k) for k in ("pay", "ugc_pay", "ugc_pay_preview", "arc_pay")):
                continue
            name = _label(episode.get("title")) or _label(arc.get("title")) or bvid
            pages = episode.get("pages") or [episode.get("page") or {}]
            # A collection entry may only describe the first part. For the
            # requested video the view response also supplies all other pages.
            if bvid == current["bvid"] and len(current.get("pages") or []) > 1:
                pages = current["pages"]
            if not isinstance(pages, list):
                continue
            for i, page in enumerate(pages, 1):
                if not isinstance(page, dict):
                    continue
                number = page.get("page", i)
                if type(number) is not int or not 1 <= number <= 999999:
                    continue
                url = f"{_VIDEO}{bvid}/" + (f"?p={number}" if number > 1 else "")
                if url in lessons:
                    continue
                title = name
                if len(pages) > 1:
                    title = f"{name} · P{number} {_label(page.get('part'))}".strip()[:300]
                duration = page.get("duration") or arc.get("duration") or episode.get("duration")
                seconds = duration if type(duration) is int and 0 < duration <= 359999 else 0
                lessons[url] = Part(len(lessons) + 1, title, seconds, url)
    return tuple(lessons.values())


async def course_catalog(url: str) -> tuple[str, tuple[Part, ...]]:
    """Resolve one public video to its collection, falling back to its own pages."""
    async with _transport(12) as client:
        data, _, _, _, canonical = await resolve_part(client, validate_url(url))
        title = _label(data["title"]) or data["bvid"]
        base = canonical.partition("?")[0]
        season = data.get("ugc_season")
        if isinstance(season, dict):
            parts = _season_parts(season, data)
            if any(p.url.partition("?")[0] == base for p in parts):
                return _label(season.get("title")) or title, parts
        pages = _pages(data, base, title)
        if not pages:
            raise VideoError(_INVALID)
        return title, tuple(pages.values())


async def metadata(url: str) -> tuple[Metadata, int]:
    """Fetch only the public view endpoint and an optional short link redirect."""
    async with _transport(8) as client:
        data, _, _, _, canonical = await resolve_part(client, validate_url(url))
        base, _, query = canonical.partition("?")
        selected = int(query.removeprefix("p=")) if query else 1
        title = _label(data["title"]) or data["bvid"]
        author = _label((data.get("owner") or {}).get("name"))
        parts = _pages(data, base, title)
        if selected not in parts:
            raise VideoError(_INVALID)
        aid = str(data.get("aid"))
        av = f"{_VIDEO}av{aid}/" if re.fullmatch(r"[1-9][0-9]{0,19}", aid) else ""
        return Metadata(title, author, _cover(data.get("pic")), tuple(parts.values()), av), selected
