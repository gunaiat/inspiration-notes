"""Presentation rules for generated video notes. Never applied to stored user edits."""

from collections import Counter
import re

from app import bailian
from app.video_preferences import WritingStyle


# A subtitle marker may be echoed with full-width punctuation or as a Markdown link.
_CLOCK = r"[0-9]{1,2}[:：][0-5][0-9][:：][0-5][0-9]"
_TIME = rf"(?:{_CLOCK}|[0-9]{{2}}[:：][0-5][0-9])"
_MARKER = re.compile(
    rf"(?P<code>`+[^`\n]+`+)|"
    rf"[\[【(（]\s*{_TIME}(?:\s*[-–—~至]\s*{_TIME})?\s*[\]】)）](?:\(https?://[^\s)]+\))?"
)
_LEADING = re.compile(rf"^{_CLOCK}(?!\d)[ \t]*[-–—|·:：]?[ \t]*")
_TRAILING = re.compile(rf"(?<!\d){_CLOCK}$")
_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_LIST = re.compile(r"^(?:[-+*]|\d+[.)])\s+")


def _clean(line: str) -> str:
    # Leave code, genuine times of day and durations in prose alone.
    cleaned = _MARKER.sub(lambda match: match["code"] or "", line)
    if cleaned != line:
        indent = line[:len(line) - len(line.lstrip())]
        cleaned = indent + cleaned.strip()
    heading = _HEADING.match(cleaned)
    if heading:
        title = _LEADING.sub("", heading[2].strip())
        title, removed = _TRAILING.subn("", title)
        if removed or cleaned != line:
            title = title.strip(" –—|·-")
        return f"{heading[1]} {title}" if title else ""
    return "" if re.fullmatch(r"#{1,6}", cleaned) and cleaned != line else cleaned


def _comparison(lines: list[str]) -> list[str]:
    """Pivot only parallel bullet rows whose columns repeat in the same order."""
    if len(lines) < 2:
        return lines
    rows = []
    for line in lines:
        match = re.fullmatch(r"[-+*] ([^：:|]{1,20})[：:]\s*([^|]+)", line)
        if not match:
            break
        values = re.split(r"[，；;]\s*", match[2].rstrip("。"))
        if len(values) < 2 or (rows and len(values) != len(rows[0]) - 1):
            break
        rows.append([match[1], *values])
    if len(rows) < 2:
        return lines
    headers = ["维度"]
    for i in range(1, len(rows[0])):
        # Take only whole space-delimited names repeated in every row. Never
        # guess a missing subject or fill in a comparison from a pronoun.
        words = rows[0][i].split(" ")
        size = 0
        for group in zip(*(row[i].split(" ") for row in rows)):
            if len(set(group)) != 1 or not group[0]:
                break
            size += 1
        name = " ".join(words[:size])
        if not name or len(name) > 40 or name in headers:
            return lines
        headers.append(name)
        for row in rows:
            value = row[i][len(name):].strip()
            if not value:
                return lines
            row[i] = value
    table = ["| " + " | ".join(row) + " |" for row in [headers, ["---"] * len(headers), *rows]]
    if len(rows) != len(lines):
        table.extend(["", *lines[len(rows):]])
    return table


def format_note(
    markdown: str, *, chapter: int | None = None, pivot: bool = True, allow_title: bool = False,
) -> str:
    """Separate blocks for Markdown readers and strip playback cues outside code."""
    result: list[str] = []
    fence = ""
    previous = ""
    compare = False
    start = 0
    for line in markdown.splitlines() + [""]:
        marker = _FENCE.match(line)
        if fence:
            result.append(line)
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = ""
            continue
        if marker:
            fence = marker[1]
        else:
            line = _clean(line)
        heading = _HEADING.match(line)
        if not line.strip():
            kind = ""
        elif heading:
            kind = "heading"
        elif line.startswith("|") and line.count("|") > 1:
            kind = "table"
        elif _LIST.match(line):
            kind = "list"
        else:
            kind = "text"
        if pivot and previous == "list" and kind != "list" and compare and not line.startswith((" ", "\t")):
            result[start:] = _comparison(result[start:])
        if heading:
            compare = bool(re.search(r"对比|比较|区别|差异|选型", heading[2]))
            if chapter and not result and heading[1] == "#":
                line = "## " + heading[2]
            elif chapter and len(heading[1]) < 3:
                line = "### " + heading[2]
        if kind and previous and (
            "heading" in (previous, kind) or (kind != previous and "table" in (previous, kind))
            or (kind == "list" and previous == "text" and not result[-1].startswith((" ", "\t")))
        ):
            result.append("")
        if kind == "list" and previous != "list":
            start = len(result)
        if kind or previous:
            result.append(line)
        previous = kind
    output = "\n".join(result).strip()
    if not output or (not allow_title and _HEADING.fullmatch(output) and "\n" not in output):
        raise bailian.GenerationError("模型未返回笔记内容，请重试。")
    if chapter and not output.startswith("## "):
        return f"## 第 {chapter} 章\n\n{output}"
    return output


_PHRASE = re.compile(r"(?=([\u3400-\u9fff]{4}))|([a-zA-Z][a-zA-Z0-9_]{3,})")
_CUE = re.compile(r"^(\[[0-9]{2}:[0-5][0-9]:[0-5][0-9]\])\s+(.+)$", re.M)


def _phrases(text: str) -> set[str]:
    return {(m[1] or m[2]).casefold() for m in _PHRASE.finditer(text)}


def _cue_index(transcript: str) -> dict[str, str]:
    """Only a phrase unique to one timestamp can suggest a playback position."""
    locations: dict[str, str] = {}
    for match in _CUE.finditer(transcript):
        for phrase in _phrases(match[2]):
            if locations.setdefault(phrase, match[1]) != match[1]:
                locations[phrase] = ""
    return locations


def _section_cue(title: str, excerpt: str, locations: dict[str, str]) -> str:
    if not locations or re.match(r"^(?:摘要|总结|自测|课后|参考答案|目录|思考题)", title):
        return ""
    # Prefer a direct heading match, otherwise require two matches in the opening paragraph.
    for text, minimum in ((title, 1), (excerpt, 2)):
        counts = Counter(locations[p] for p in _phrases(text) if locations.get(p)).most_common(2)
        if counts and counts[0][1] >= minimum and (len(counts) == 1 or counts[0][1] > counts[1][1]):
            return " " + counts[0][0]
    return ""


def finish_layout(note: str, transcript: str, style: WritingStyle) -> str:
    """V3 repairs only unambiguous structural issues, never fills missing facts."""
    locations = _cue_index(transcript) if style.timestamps else {}
    lines = note.splitlines()
    result: list[str] = []
    fence, last_depth = "", 1
    for i, line in enumerate(lines):
        marker = _FENCE.match(line)
        if marker or fence:
            if not fence:
                fence = marker[1]
            elif marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = ""
        elif heading := _HEADING.fullmatch(line):
            if i or len(heading[1]) > 1:
                last_depth = max(2, min(last_depth + 1, len(heading[1])))
                line = "#" * last_depth + " " + heading[2]
                if last_depth == 2 and locations:
                    lead = lines[i + 2][:300] if i + 2 < len(lines) and not lines[i + 2].startswith("#") else ""
                    line += _section_cue(heading[2], lead, locations)
        elif line.startswith("|") and line.endswith("|") and i and lines[i - 1].startswith("|"):
            # Extend short separator dashes only where they match the whole header row.
            cells = [col.strip() for col in line[1:-1].split("|")]
            if (len(cells) >= 2 and line.count("|") == lines[i - 1].count("|")
                    and all(re.fullmatch(r":?-+:?", cell) for cell in cells)):
                line = "| " + " | ".join(re.sub(r"-+", "---", c) for c in cells) + " |"
        elif (len(line) >= 32 and line[0].isalpha() and "|" not in line and not line.endswith(("：", ":")) and len(result) >= 2
              and (len(result) == 2 or not result[-3])
              and not result[-1] and line == result[-2] and (i + 1 == len(lines) or not lines[i + 1])):
            result.pop()
            continue
        result.append(line)
    return "\n".join(result)
