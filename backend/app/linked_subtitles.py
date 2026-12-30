"""Inspect private timed subtitles without storing them or calling a provider."""

import re

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app import bilibili, subtitle_quality
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request
from app.video_selection import Ranges, Second

router = APIRouter(
    prefix="/api/tasks", tags=["video"], dependencies=[Depends(require_local_request)], route_class=PrivateInputRoute
)
_CUE = re.compile(r"\[([0-9]{2}):([0-5][0-9]):([0-5][0-9])\] ([^\x00-\x1f\x7f\x85\u2028\u2029\ud800-\udfff]+)")


class SubtitleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=bilibili.MAX_TRANSCRIPT_CHARS, repr=False)
    duration: Second = 0
    ranges: Ranges = Field(default=(), max_length=10)


def inspect_subtitle(text: str, duration: int, ranges: bilibili.Ranges = ()) -> dict:
    """Validate the same canonical cue stream during preview and generation."""
    if not text or len(text) > bilibili.MAX_TRANSCRIPT_CHARS:
        raise bilibili.VideoError("请使用有内容、解析后不超过 24 万字的字幕。")
    latest = 0
    for index, line in enumerate(text.split("\n"), 1):
        match = _CUE.fullmatch(line)
        if not match or not match[4].strip():
            raise bilibili.VideoError(f"第 {index} 条字幕时间或内容有误，请检查字幕文件。")
        latest = max(latest, int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3]))
    # Cue start times are in seconds. Include the final cue in the half-open window.
    if duration == 0:
        duration = latest + 1
    if type(duration) is not int or not 0 < duration <= 359999:
        raise bilibili.VideoError("请检查视频时长和字幕时间。")
    bilibili.validate_ranges(ranges, duration)
    cleaned = subtitle_quality.clean(text, duration, ranges)
    if not cleaned:
        raise bilibili.VideoError("所选范围内没有可用字幕，请检查文件与视频是否匹配，或调整时间区间。")
    return {
        "text": cleaned, "duration": duration, "sample": cleaned[:420],
        "quality": subtitle_quality.analyze(text, duration, ranges),
    }


@router.post("/inspect-subtitle")
def inspect_upload(
    payload: SubtitleRequest, x_expected_account: str = Header(), owner: str = Depends(require_user),
) -> dict:
    try:
        result = inspect_subtitle(payload.text, payload.duration, payload.ranges)
    except bilibili.VideoError as exc:
        raise HTTPException(422, str(exc)) from None
    return {key: result[key] for key in ("sample", "duration", "quality")}
