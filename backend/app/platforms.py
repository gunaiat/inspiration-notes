"""Canonical public video URLs and platform-independent metadata, captions and audio."""

import asyncio
from dataclasses import dataclass, field
from hashlib import sha256
import html
import json
import math
import re
from urllib.parse import parse_qs, urlsplit

from app import bilibili, media_http
from app.media_http import download as download, download_direct as download_direct, validate_direct as validate_direct

_BAD = "请粘贴有效的 B 站、YouTube、抖音、小红书或西瓜视频公开链接。"
_LIMITED = "平台未提供可读取的公开视频，可能需要登录或验证。请改用其他公开链接或导入本地文件。"
_SHORT = {"v.douyin.com", "xhslink.com"}
_YT_ID = r"[a-zA-Z0-9_-]{11}"
_NUMBER = r"[0-9]{1,20}"
_CODE = r"[a-zA-Z0-9_-]{1,64}"
_BASE = {
    "youtube": "https://www.youtube.com/watch?v=",
    "douyin": "https://www.douyin.com/video/",
    "xiaohongshu": "https://www.xiaohongshu.com/explore/",
    "ixigua": "https://www.ixigua.com/",
}


def _query_id(query: str, key: str, pattern: str) -> str:
    values = parse_qs(query, keep_blank_values=True).get(key, [])
    if len(values) == 1 and re.fullmatch(pattern, values[0]):
        return values[0]
    raise ValueError(_BAD)


def _normalize(url: str) -> tuple[str, str]:
    if not isinstance(url, str) or len(url) > 2048 or re.search(r"[\s\\\x00-\x1f\x7f]", url.strip()):
        raise ValueError(_BAD)
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        raise ValueError(_BAD) from None
    host, path = parsed.netloc.lower(), parsed.path
    if parsed.scheme not in ("http", "https"):
        raise ValueError(_BAD)
    if host in ("www.bilibili.com", "bilibili.com", "m.bilibili.com", "b23.tv"):
        return "bilibili", bilibili.validate_url(url)
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        if path == "/watch":
            return "youtube", _BASE["youtube"] + _query_id(parsed.query, "v", _YT_ID)
        if m := re.fullmatch(rf"/(?:shorts|embed|live)/({_YT_ID})/?", path):
            return "youtube", _BASE["youtube"] + m[1]
    if host == "youtu.be" and (m := re.fullmatch(rf"/({_YT_ID})/?", path)):
        return "youtube", _BASE["youtube"] + m[1]
    if host in ("www.douyin.com", "douyin.com", "m.douyin.com"):
        if path == "/":
            return "douyin", _BASE["douyin"] + _query_id(parsed.query, "modal_id", _NUMBER)
        if m := re.fullmatch(rf"/video/({_NUMBER})/?", path):
            return "douyin", _BASE["douyin"] + m[1]
    if host == "www.iesdouyin.com" and (m := re.fullmatch(rf"/share/video/({_NUMBER})/?", path)):
        return "douyin", _BASE["douyin"] + m[1]
    if host == "v.douyin.com" and re.fullmatch(rf"/{_CODE}/?", path):
        return "douyin", f"https://{host}{path.rstrip('/')}/"
    if host in ("www.xiaohongshu.com", "xiaohongshu.com"):
        if m := re.fullmatch(r"/(?:explore|discovery/item)/([a-fA-F0-9]{24})/?", path):
            return "xiaohongshu", _BASE["xiaohongshu"] + m[1].lower()
    if host == "xhslink.com" and re.fullmatch(rf"/(?:a/)?{_CODE}/?", path):
        return "xiaohongshu", f"https://{host}{path.rstrip('/')}"
    if host in ("www.ixigua.com", "ixigua.com", "m.ixigua.com"):
        if m := re.fullmatch(rf"/(?:video/)?({_NUMBER})/?", path):
            return "ixigua", _BASE["ixigua"] + m[1] + "/"
    raise ValueError(_BAD)


def validate_url(url: str) -> str:
    return _normalize(url)[1]


def platform(url: str) -> str:
    return _normalize(url)[0]


@dataclass(frozen=True)
class _Public:
    url: str
    site: str
    title: str
    duration: int
    info: dict = field(repr=False)


async def _public(site: str, url: str) -> _Public:
    from app.platform_extractor import extract

    if urlsplit(url).hostname in _SHORT:
        try:
            async with asyncio.timeout(10):
                target_site, url = _normalize(await media_http.redirect(url, site))
            if site != target_site or urlsplit(url).hostname in _SHORT:
                raise ValueError
        except (ValueError, TimeoutError):
            raise bilibili.VideoError("无法解析分享短链接，请粘贴完整的视频地址。") from None
    info = await extract(url, site)
    expected = url.removeprefix(_BASE[site]).rstrip("/")
    if (not isinstance(info, dict) or info.get("_type", "video") != "video" or str(info.get("id")) != expected
            or info.get("is_live") or info.get("live_status") not in (None, "not_live", "was_live")):
        raise bilibili.VideoError(_LIMITED)
    if info.get("availability") not in (None, "public") or info.get("is_private") or info.get("has_drm"):
        raise bilibili.AccessRestricted(_LIMITED)
    duration = info.get("duration")
    # Some extractors (e.g. XiaoHongShu) report duration per format only.
    if not duration and isinstance(info.get("formats"), list):
        duration = next((fmt["duration"] for fmt in info["formats"] if isinstance(fmt, dict) and fmt.get("duration")), None)
    if type(duration) not in (int, float) or not 0 < duration <= 359999:
        raise bilibili.VideoError(_LIMITED)
    title = _label(info.get("title")) or _label(info.get("description")) or expected
    return _Public(url, site, title, math.ceil(duration), info)


def _label(value: object) -> str:
    return " ".join(value.split())[:300].encode("utf-8", "ignore").decode() if isinstance(value, str) else ""


async def metadata(url: str) -> tuple[bilibili.Metadata, int]:
    site, clean = _normalize(url)
    if site == "bilibili":
        return await bilibili.metadata(url)
    video = await _public(site, clean)
    part = bilibili.Part(1, video.title, video.duration, video.url)
    author = _label(video.info.get("channel")) or _label(video.info.get("uploader"))
    cover = f"https://i.ytimg.com/vi/{video.info['id']}/hqdefault.jpg" if site == "youtube" else ""
    return bilibili.Metadata(video.title, author, cover, (part,)), 1


async def course_catalog(url: str) -> tuple[str, tuple[bilibili.Part, ...]]:
    if platform(url) == "bilibili":
        return await bilibili.course_catalog(url)
    info, _ = await metadata(url)
    return info.title, info.parts


def _audio(video: _Public) -> str:
    choices = []
    restricted = False
    formats = video.info.get("formats")
    for fmt in formats if isinstance(formats, list) else ():
        if not isinstance(fmt, dict) or fmt.get("acodec") == "none":
            continue
        if fmt.get("has_drm"):
            restricted = True
            continue
        if (fmt.get("protocol") not in (None, "https") or fmt.get("fragments") or fmt.get("manifest_url")
                or fmt.get("ext") not in ("mp4", "m4a", "webm", None)):
            continue
        url = fmt.get("url")
        if media_http.media_platform(url) != video.site or re.search(r"\.(?:m3u8|mpd)(?:[?#]|$)", url, re.I):
            continue
        size = fmt.get("filesize") or fmt.get("filesize_approx")
        if type(size) not in (int, float) or not size > 0:
            size = media_http.MAX_BYTES
        if size <= media_http.MAX_BYTES:
            choices.append((fmt.get("vcodec") != "none", size, url))
    if not choices:
        if restricted:
            raise bilibili.AccessRestricted("平台音轨受保护，未找到可直接读取的公开音轨，请改用可用字幕或导入本地文件。")
        raise bilibili.VideoError("平台未提供可直接读取的公开音轨，请改用可用字幕或导入本地文件。")
    return min(choices)[2]


def _tracks(video: _Public):
    tracks = []
    seen = set()
    for key in ("subtitles", "automatic_captions"):
        groups = video.info.get(key)
        if not isinstance(groups, dict):
            continue
        for lang, formats in groups.items():
            if not isinstance(lang, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", lang) or not isinstance(formats, list):
                continue
            available = {}
            for fmt in formats:
                if not isinstance(fmt, dict) or fmt.get("ext") not in ("json3", "vtt", "srt"):
                    continue
                url = fmt.get("url")
                if not isinstance(url, str) or "tlang=" in url:
                    continue
                available[fmt["ext"]] = url
            if not available:
                continue
            ext = next(ext for ext in ("json3", "vtt", "srt") if ext in available)
            if available[ext] in seen:
                continue
            seen.add(available[ext])
            track_id = sha256(f"{video.url}:{key}:{lang}".encode()).hexdigest()[:16]
            tracks.append((track_id, lang, key == "automatic_captions", ext, available[ext]))
    # Some videos expose dozens of tracks in arbitrary order. Keep Chinese, the
    # original language, and English available even with the bounded request count.
    original = video.info.get("language")
    return sorted(tracks, key=lambda t: (not t[1].startswith("zh"), t[1] != original,
                                         not t[1].startswith("en"), t[2]))[:8]


def _cues(data: bytes, ext: str) -> list[dict]:
    if ext == "json3":
        cues = []
        for evt in json.loads(data)["events"]:
            if not isinstance(evt, dict) or not evt.get("segs"):
                continue
            text = "".join(s.get("utf8", "") for s in evt["segs"])
            start = evt.get("tStartMs")
            cues.append({"from": start / 1000 if type(start) in (int, float) else None, "content": text})
        return cues
    cues = []
    for block in re.split(r"\n[ \t]*\n", data.decode("utf-8-sig").replace("\r\n", "\n")):
        match = re.search(r"^(?:(\d{1,2}):)?([0-5]\d):([0-5]\d)[.,]\d{3}\s+-->[^\n]*\n", block, re.M)
        if match:
            start = int(match[1] or 0) * 3600 + int(match[2]) * 60 + int(match[3])
            text = html.unescape(re.sub(r"<[^>\n]{1,200}>", "", block[match.end():]))
            cues.append({"from": start, "content": text})
        elif "-->" in block:
            # Count malformed cue times without dropping the rest of the track.
            cues.append({})
    return cues


async def _captions(
    video: _Public, ranges: bilibili.Ranges, source: str, *, preview: bool, inspection: bilibili.Inspection | None = None,
    preferred_only: bool = False,
):
    if ranges or not preview:
        bilibili.validate_ranges(ranges, video.duration)
    result = inspection.tracks if inspection else []
    tracks = _tracks(video)
    candidates = tracks[:1] if preferred_only else tracks
    failed = None
    try:
        async with asyncio.timeout(24):
            for track_id, lang, auto, ext, url in candidates:
                if source not in ("auto", track_id):
                    continue
                try:
                    data, _ = await media_http.read(url, video.site)
                except bilibili.ConnectionFailure as exc:
                    failed = exc
                    continue
                except bilibili.AccessRestricted as exc:
                    if inspection:
                        inspection.failure = exc
                    continue
                except bilibili.VideoError:
                    continue
                try:
                    cues = _cues(data, ext)
                    text, invalid = bilibili._transcript(
                        {"body": cues}, video.duration, ranges, preview=preview and inspection is None,
                    )
                    text.encode("utf-8")
                except (KeyError, TypeError, ValueError, AttributeError, RecursionError, OverflowError):
                    continue
                if text:
                    track = bilibili.CaptionTrack(track_id, lang, auto, text)
                    if inspection:
                        inspection.add(track, invalid, video.duration, ranges)
                    else:
                        result.append(track)
                    if not preview:
                        break
    except TimeoutError:
        if not result:
            raise bilibili.ConnectionFailure("读取视频字幕超时，请稍后重试。") from None
    if not result and failed:
        # A network outage is not evidence that the video has no captions.
        # Do not fall through to a potentially billable transcription.
        raise failed
    if not result and source != "auto":
        raise bilibili.VideoError("所选字幕不可用或在指定区间内没有内容，请重新预览字幕或选择语音转写。")
    if inspection and preferred_only and len(tracks) > 1:
        inspection.mark_partial()
    return tuple(result)


async def caption_tracks(url: str, *, ranges: bilibili.Ranges = ()) -> tuple[bilibili.CaptionTrack, ...]:
    site, clean = _normalize(url)
    if site == "bilibili":
        return await bilibili.caption_tracks(url, ranges=ranges)
    video = await _public(site, clean)
    tracks = await _captions(video, ranges, "auto", preview=True)
    if not tracks:
        try:
            _audio(video)
        except bilibili.VideoError:
            raise bilibili.VideoError("能读取视频信息，但未找到可用的公开字幕或音轨。请导入本地文件或字幕。") from None
    return tracks


async def inspect_sources(
    url: str, *, ranges: bilibili.Ranges = (), preferred_only: bool = False,
) -> bilibili.Inspection:
    site, clean = _normalize(url)
    if site == "bilibili":
        return await bilibili.inspect_sources(url, ranges=ranges, preferred_only=preferred_only)
    video = await _public(site, clean)
    if ranges:
        bilibili.validate_ranges(ranges, video.duration)
    result = bilibili.Inspection()
    try:
        _audio(video)
        result.audio = "available"
    except bilibili.VideoError as exc:
        result.audio = "unavailable"
        if isinstance(exc, bilibili.AccessRestricted):
            result.failure = exc
    await _captions(video, ranges, "auto", preview=True, inspection=result, preferred_only=preferred_only)
    return result


async def resolve(url: str, *, source: str = "auto", ranges: bilibili.Ranges = ()) -> bilibili.Video:
    try:
        site, clean = _normalize(url)
    except ValueError as exc:
        raise bilibili.VideoError(str(exc)) from None
    if site == "bilibili":
        if source == "auto" and not ranges:
            return await bilibili.resolve(url)
        return await bilibili.resolve(url, source=source, ranges=ranges)
    video = await _public(site, clean)
    if source != "asr":
        captions = await _captions(video, ranges, source, preview=False)
        if captions:
            return bilibili.Video(video.title, video.url, video.duration, transcript=captions[0].sample)
    else:
        bilibili.validate_ranges(ranges, video.duration)
    return bilibili.Video(video.title, video.url, video.duration, audio_url=_audio(video))
