"""Keep a video's public identity separate from private inputs and their lifetime."""

from dataclasses import replace
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import bilibili, linked_subtitles, local_media, media, note_sources, subtitle_quality
from app.video_selection import Second


class Supplement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    media_url: str | None = Field(default=None, repr=False)
    public_captions: bool = False
    subtitle: str | None = Field(default=None, min_length=1, max_length=bilibili.MAX_TRANSCRIPT_CHARS, repr=False)
    # These labels can come from an offline client. Never use them to identify a video or authorize reuse.
    title: str = Field(default="", max_length=300)
    duration: Second = 0
    author: str = Field(default="", max_length=300)
    cover: str = Field(default="", max_length=1024)

    @field_validator("media_url")
    @classmethod
    def private_only(cls, url: str | None) -> str | None:
        return local_media.validate_url(url) if url is not None else None

    @field_validator("title", "author")
    @classmethod
    def label(cls, value: str) -> str:
        return " ".join(value.split())

    @field_validator("cover")
    @classmethod
    def image(cls, url: str) -> str:
        if re.fullmatch(r"https://i\.ytimg\.com/vi/[\w-]{11}/hqdefault\.jpg", url, re.ASCII):
            return url
        return bilibili._cover(url)

    @model_validator(mode="after")
    def check(self):
        if not self.media_url and not self.subtitle:
            raise ValueError("Missing private input")
        if self.public_captions and (not self.media_url or self.subtitle):
            raise ValueError("Only use the local file as an audio source")
        return self


def provenance(extra: Supplement | None, repairs: bilibili.Ranges) -> note_sources.Provenance | None:
    if extra:
        return note_sources.Provenance(
            material="subtitle" if extra.subtitle else "audio" if extra.public_captions else "media",
            author=extra.author, cover=extra.cover, repairs=repairs,
        )
    if repairs:
        return note_sources.Provenance(repairs=repairs)
    return None


async def resolve(
    owner: str, url: str, mode: str, ranges: bilibili.Ranges, extra: Supplement | None, repairs: bilibili.Ranges,
) -> bilibili.Video:
    """Never fall back from an unavailable private input to the link's public media."""
    file = extra.media_url if extra else None
    if extra and extra.subtitle:
        duration = extra.duration
        if file:
            metadata, _ = await local_media.metadata(file, owner=owner)
            duration = metadata.parts[0].duration
        result = linked_subtitles.inspect_subtitle(extra.subtitle, duration, ranges)
        video = bilibili.Video(extra.title or "补充字幕", url, result["duration"], transcript=result["text"])
    elif extra and extra.public_captions:
        # The track id pins the public text. The staged file supplies only the requested gap audio.
        video = await media.resolve(owner, url, mode, ranges)
        if not video.transcript:
            raise bilibili.VideoError("所选公开字幕不可用，请重新检测。")
    else:
        video = await media.resolve(owner, file or url, mode, ranges)
        if extra:
            video = replace(video, url=url, title=extra.title or video.title)
    if not repairs:
        return video

    # Re-check against the actual selected track before sending any audio. In particular
    # a stale preview must never turn a gap-only request into whole-video transcription.
    bilibili.validate_ranges(repairs, video.duration)
    report = subtitle_quality.analyze(video.transcript, video.duration, ranges)
    offered = {(gap["start"], gap["end"]) for gap in report["gaps"]}
    if not report["count"] or not set(repairs) <= offered:
        raise bilibili.VideoError("字幕或缺段范围已变化，请重新检测后选择补录区间。")
    audio = await media.resolve(owner, file or video.url, "asr", repairs)
    if not audio.audio_url or audio.url != (file or video.url):
        raise bilibili.VideoError("补录音轨与所选视频不匹配，请重新检测，或补充同一视频的音频。")
    return replace(video, audio_url=audio.audio_url)
