"""Public URL handling, guest-only extraction and caption/source selection, entirely offline."""

import asyncio
from base64 import b64encode
from dataclasses import asdict
import json
from unittest.mock import AsyncMock

import pytest

from app import bilibili, media_http, platform_extractor, platforms


VIDEO = "https://www.youtube.com/watch?v=12345_678-A"
AUDIO = "https://cdn.googlevideo.com/track?signature=test"
NOTES = "https://www.xiaohongshu.com/explore/0123456789abcdef01234567"
MOVIE = "https://www.ixigua.com/123456789/"
PUBLIC = {"id": "12345_678-A", "title": " 公开\n教程 ", "duration": 12.1, "channel": "课程作者"}
TRACK = "https://www.youtube.com/api/timedtext?sig=secret"
FORMATS = [
    {"url": AUDIO, "vcodec": "none", "ext": "webm", "filesize": 5000},
    {"url": AUDIO + "-video", "vcodec": "h264", "ext": "mp4", "filesize": 2000},
]


@pytest.mark.parametrize("url,site,canonical", [
    ("https://youtu.be/12345_678-A?si=private", "youtube", VIDEO),
    ("https://www.youtube.com/watch?list=123&v=12345_678-A&t=12", "youtube", VIDEO),
    ("http://m.youtube.com/shorts/12345_678-A", "youtube", VIDEO),
    ("https://youtube.com/embed/12345_678-A", "youtube", VIDEO),
    ("https://www.douyin.com/?modal_id=123&from=a", "douyin", "https://www.douyin.com/video/123"),
    ("https://www.iesdouyin.com/share/video/123/", "douyin", "https://www.douyin.com/video/123"),
    ("https://v.douyin.com/A-B/?utm=hidden", "douyin", "https://v.douyin.com/A-B/"),
    ("http://xhslink.com/a/zZyZ?from=ad", "xiaohongshu", "https://xhslink.com/a/zZyZ"),
    ("https://xiaohongshu.com/discovery/item/0123456789ABCDEF01234567?xsec_token=secret", "xiaohongshu", NOTES),
    ("https://m.ixigua.com/video/123456789", "ixigua", MOVIE),
    ("https://b23.tv/demo?p=2&from=share", "bilibili", "https://b23.tv/demo?p=2"),
])
def test_normalizes_only_public_video_ids(url, site, canonical):
    assert platforms.platform(url) == site
    assert platforms.validate_url(url) == canonical
    assert platforms.validate_url(canonical) == canonical
    if site != "bilibili":
        assert platform_extractor._EXTRACTORS[site].suitable(canonical) or canonical.startswith(("https://v.", "https://xhslink."))


@pytest.mark.parametrize("url", [
    "https://youtu.be@attacker.example/12345_678-A", "https://www.youtube.com:443/watch?v=12345_678-A",
    "https://www.youtube.com.attacker.example/watch?v=12345_678-A", VIDEO + "&v=aaaaaaaaaaa",
    "https://www.youtube.com/playlist?list=abcdefghijk", "https://www.youtube.com/watch?v=short",
    "https://127.0.0.1/video/1", "https://m.douyin.com/video/../123", "file:///tmp/a.mp4",
    "https://www.xiaohongshu.com/explore/123", "https://xhslink.com/x\\y", "https://www.ixigua.com/a/123",
])
def test_rejects_ambiguous_and_unsupported_links(url):
    with pytest.raises(ValueError):
        platforms.validate_url(url)


def public(monkeypatch, **fields):
    extract = AsyncMock(return_value={**PUBLIC, **fields})
    monkeypatch.setattr(platform_extractor, "extract", extract)
    return extract


def test_preview_never_includes_private_media_urls(monkeypatch):
    extract = public(monkeypatch, formats=FORMATS)
    meta, part = asyncio.run(platforms.metadata("https://youtu.be/12345_678-A?si=private"))
    extract.assert_awaited_once_with(VIDEO, "youtube")
    assert meta.title == "公开 教程" and meta.author == "课程作者" and part == 1
    assert meta.parts == (bilibili.Part(1, meta.title, 13, VIDEO),)
    assert "signature" not in repr(meta)
    assert asyncio.run(platforms.course_catalog(VIDEO)) == (meta.title, meta.parts)


@pytest.mark.parametrize("fields", [
    {"_type": "playlist"}, {"availability": "unlisted"}, {"availability": "private"},
    {"availability": "needs_auth"}, {"has_drm": True}, {"live_status": "is_live"}, {"is_live": True},
    {"id": "not-matching"}, {"duration": -1}, {"duration": True}, {"duration": float("nan")},
])
def test_rejects_nonpublic_mismatched_or_invalid_metadata(monkeypatch, fields):
    public(monkeypatch, **fields)
    with pytest.raises(bilibili.VideoError):
        asyncio.run(platforms.metadata(VIDEO))


def test_short_links_only_expand_once_and_within_site(monkeypatch):
    share = "https://xhslink.com/a/abc"
    redirect = AsyncMock(return_value=NOTES + "?xsec_token=secret")
    monkeypatch.setattr(media_http, "redirect", redirect)
    extract = public(monkeypatch, id=NOTES.rsplit("/", 1)[-1], duration=None, formats=[{"duration": 30.2}])
    info, _ = asyncio.run(platforms.metadata(share))
    assert info.parts[0].duration == 31 and info.parts[0].url == NOTES
    extract.assert_awaited_once_with(NOTES, "xiaohongshu")
    for invalid in [share, VIDEO, "http://localhost:9999"]:
        redirect.return_value = invalid
        with pytest.raises(bilibili.VideoError):
            asyncio.run(platforms.resolve(share))
    assert extract.await_count == 1


def test_manual_and_auto_subtitles_have_stable_ids_and_obey_ranges(monkeypatch):
    public(monkeypatch, subtitles={"en": [{"ext": "vtt", "url": TRACK + "&lang=en"}]},
           automatic_captions={"zh": [{"ext": "json3", "url": TRACK}]}, formats=FORMATS)

    async def read(url, site):
        assert site == "youtube"
        if url == TRACK:
            events = [{"tStartMs": i * 1000, "segs": [{"utf8": f"内容 {i}"}]} for i in range(10)]
            return json.dumps({"events": events}).encode(), "application/json"
        return b"WEBVTT\r\n\r\n00:03.504 --> 00:04.100\r\n<b>study</b> &amp; learn", "text/vtt"

    monkeypatch.setattr(media_http, "read", read)
    auto, manual = asyncio.run(platforms.caption_tracks(VIDEO))
    assert auto.automatic and len(auto.sample.splitlines()) == 6 and "secret" not in repr(asdict(auto))
    assert not manual.automatic and manual.sample == "[00:00:03] study & learn"
    assert asyncio.run(platforms.resolve(VIDEO, source=manual.id)).transcript == manual.sample
    selected = asyncio.run(platforms.resolve(VIDEO, ranges=((2, 3), (7, 8))))
    assert selected.transcript == "[00:00:02] 内容 2\n[00:00:07] 内容 7"
    assert selected.audio_url == ""
    with pytest.raises(bilibili.VideoError, match="所选字幕"):
        asyncio.run(platforms.resolve(VIDEO, source=manual.id, ranges=((9, 10),)))
    with pytest.raises(bilibili.VideoError, match="时间区间"):
        asyncio.run(platforms.resolve(VIDEO, ranges=((1, 16),)))


def test_long_video_previews_and_caption_errors_do_not_trigger_asr(monkeypatch):
    public(monkeypatch, subtitles={"en": [{"ext": "srt", "url": TRACK}]}, duration=8000, formats=FORMATS)
    read = AsyncMock(return_value=(b"1\n00:00:01,000 --> 00:00:05,000\nlesson", "text/plain"))
    monkeypatch.setattr(media_http, "read", read)
    assert asyncio.run(platforms.caption_tracks(VIDEO))[0].sample.endswith("lesson")
    with pytest.raises(bilibili.VideoError, match="2 小时"):
        asyncio.run(platforms.resolve(VIDEO))
    read.side_effect = bilibili.ConnectionFailure("连接中断")
    with pytest.raises(bilibili.ConnectionFailure):
        asyncio.run(platforms.resolve(VIDEO, ranges=((1, 2),)))
    audio = asyncio.run(platforms.resolve(VIDEO, source="asr", ranges=((1, 2),)))
    assert audio.audio_url == AUDIO and not audio.transcript and "signature" not in repr(audio)
    assert read.await_count == 2


def test_batch_inspection_only_reads_preferred_subtitle_and_leaves_alternatives_unconfirmed(monkeypatch):
    public(monkeypatch, subtitles={"en": [{"ext": "vtt", "url": TRACK + "&lang=en"}],
                                  "zh": [{"ext": "vtt", "url": TRACK}]})
    read = AsyncMock(return_value=(b"", "text/vtt"))
    monkeypatch.setattr(media_http, "read", read)
    report = asyncio.run(platforms.inspect_sources(VIDEO, preferred_only=True))
    read.assert_awaited_once_with(TRACK, "youtube")
    assert not report.tracks and report.audio == "unknown" and "尚未检测" in str(report.failure)
    read.return_value = (b"WEBVTT\n\n00:01.000 --> 00:02.000\nIntro", "text/vtt")
    full = asyncio.run(platforms.inspect_sources(VIDEO))
    assert [track.language for track in full.tracks] == ["zh", "en"]
    assert read.await_count == 3


def test_inspection_distinguishes_restricted_audio_from_unavailable_and_public_alternatives(monkeypatch):
    protected = {"url": AUDIO, "has_drm": True}
    public(monkeypatch, formats=[protected])
    report = asyncio.run(platforms.inspect_sources(VIDEO))
    assert report.audio == "unavailable" and isinstance(report.failure, bilibili.AccessRestricted)
    public(monkeypatch, formats=[protected, *FORMATS])
    report = asyncio.run(platforms.inspect_sources(VIDEO))
    assert report.audio == "available" and report.failure is None


def test_no_audio_or_no_guest_access_never_downgrades_to_unsafe_formats(monkeypatch):
    public(monkeypatch, formats=[
        {"url": AUDIO, "filesize": media_http.MAX_BYTES + 1}, {"url": AUDIO, "has_drm": True},
        {"url": AUDIO, "acodec": "none"}, {"url": AUDIO, "fragments": [1]},
        {"url": "https://cdn.googlevideo.com/test.m3u8", "ext": "mp4"},
        {"url": "https://cdn.xhscdn.com/a.mp4"}, {"url": "https://untrusted.example/a.mp4"},
        {"url": "file:///tmp/a.mp4"}, {"url": None},
    ])
    assert asyncio.run(platforms.metadata(VIDEO))[0].parts
    with pytest.raises(bilibili.VideoError, match="可用的公开字幕或音轨"):
        asyncio.run(platforms.caption_tracks(VIDEO))
    with pytest.raises(bilibili.VideoError, match="公开音轨"):
        asyncio.run(platforms.resolve(VIDEO))


def test_real_extractor_takes_only_anonymous_metadata_from_bounded_client(monkeypatch):
    # Exercise the pinned package and HTTP adapter with a static, invented video.
    audio = "https://cdn.ixiguavideo.com/test.m4a"
    url = b64encode(audio.encode()).decode()
    resource = {"dynamic_video": {"dynamic_audio_list": [{"main_url": url}]}}
    record = {"title": "示例", "duration": 4, "videoResource": {"normal": resource}}
    payload = {"anyVideo": {"gidInformation": {"packerData": {"video": record}}}}
    page = '<script id="SSR_HYDRATED_DATA">window._SSR_HYDRATED_DATA=' + json.dumps(payload) + '</script>'

    async def read(url, site, **kwargs):
        assert url == MOVIE and site == "ixigua" and kwargs["data"] is None
        return page.encode(), "text/html"

    monkeypatch.setattr(media_http, "read", read)
    video = asyncio.run(platforms.resolve(MOVIE))
    assert video.title == "示例" and video.duration == 4 and video.audio_url == audio
