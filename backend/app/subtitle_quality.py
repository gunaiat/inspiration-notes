"""Local diagnostics on the same second-resolution timeline used for generation."""

from dataclasses import dataclass, field
import re

from app import bilibili

_CUE = re.compile(r"^\[([0-9]{2}):([0-5][0-9]):([0-5][0-9])\]\s*(.+)$")
_MIN_GAP = 45
# Cue timestamps are approximate starts. Avoid transcribing the end of the
# preceding sentence or the beginning of the next one a second time.
_AFTER_CUE = 5
_BEFORE_CUE = 2


@dataclass
class _Timeline:
    cues: list[tuple[int, str]] = field(default_factory=list)
    duplicates: int = 0
    out_of_order: int = 0
    out_of_bounds: int = 0


def _timeline(text: str, duration: int, ranges: bilibili.Ranges) -> _Timeline:
    timeline = _Timeline()
    previous = -1
    entries = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = _CUE.fullmatch(line.strip())
        if not match:
            timeline.out_of_bounds += 1
            continue
        second = int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3])
        if second >= duration:
            timeline.out_of_bounds += 1
            continue
        if ranges and not any(start <= second < end for start, end in ranges):
            continue
        timeline.out_of_order += second < previous
        previous = second
        entries.append((second, " ".join(match[4].split())))

    # Preserve the order of different lines within the same second, and
    # preserve deliberate repetitions later in the recording.
    seen = set()
    for second, body in sorted(entries, key=lambda item: item[0]):
        if (second, body) in seen:
            timeline.duplicates += 1
            continue
        seen.add((second, body))
        if timeline.cues:
            last, phrase = timeline.cues[-1]
            # A short rolling caption can appear on successive frames.
            # Never collapse separately timed paragraphs or brief responses.
            if (second - last <= 3 and 6 <= len(body) < 80 and body == phrase
                    and (not ranges or any(start <= last <= second < end for start, end in ranges))):
                timeline.duplicates += 1
                continue
        timeline.cues.append((second, body))
    return timeline


def analyze(text: str, duration: int, ranges: bilibili.Ranges = ()) -> dict:
    """Inspect each selected interval separately. Never flag intentionally excluded time."""
    timeline = _timeline(text, duration, ranges)
    cues = timeline.cues
    gaps = []
    intervals = ranges or ((0, duration),)
    for start, end in intervals:
        cursor = start
        for second, _ in cues:
            if not start <= second < end:
                continue
            stop = second - _BEFORE_CUE
            if stop - cursor >= _MIN_GAP:
                gaps.append(dict(start=cursor, end=stop, kind="head" if cursor == start else "middle"))
            cursor = second + _AFTER_CUE
        if end - cursor >= _MIN_GAP:
            gaps.append(dict(start=cursor, end=end, kind="tail"))

    # Match the recognizer's ten-range limit. Select the longest gaps first,
    # then present them in playback order for FFmpeg and the user.
    if len(gaps) > 10:
        gaps.sort(key=lambda item: item["end"] - item["start"], reverse=True)
        gaps = sorted(gaps[:10], key=lambda item: item["start"])
    seconds = sum(end - start for start, end in intervals)
    chars = sum(len(body) for _, body in cues)
    return dict(
        count=len(cues), duplicates=timeline.duplicates, out_of_order=timeline.out_of_order,
        out_of_bounds=timeline.out_of_bounds, last_second=cues[-1][0] if cues else 0,
        sparse=seconds >= 90 and (len(cues) * 30 < seconds or chars * 4 < seconds), gaps=gaps,
    )


def clean(text: str, duration: int, ranges: bilibili.Ranges = ()) -> str:
    """Return sorted, deduplicated timed cues within the selected half-open intervals."""
    lines = []
    for second, body in _timeline(text, duration, ranges).cues:
        minutes, s = divmod(second, 60)
        h, m = divmod(minutes, 60)
        lines.append(f"[{h:02}:{m:02}:{s:02}] {body}")
    result = "\n".join(lines)
    if len(result) > bilibili.MAX_TRANSCRIPT_CHARS:
        raise bilibili.VideoError("合并后的字幕超过可处理的上限，请缩小时间范围。")
    return result


def combine(text: str, extra: str, duration: int, ranges: bilibili.Ranges = ()) -> str:
    return clean(text + "\n" + extra, duration, ranges)
