"""Presentation rules for generated video notes. Never applied to stored user edits."""

import re

from app import bailian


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


def format_note(markdown: str, *, chapter: int | None = None) -> str:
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
        if previous == "list" and kind != "list" and compare and not line.startswith((" ", "\t")):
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
    if not output or (_HEADING.fullmatch(output) and "\n" not in output):
        raise bailian.GenerationError("模型未返回笔记内容，请重试。")
    if chapter and not output.startswith("## "):
        return f"## 第 {chapter} 章\n\n{output}"
    return output
