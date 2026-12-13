"""Generate one video note, reusing validated chapters from an interrupted task."""

from collections.abc import Awaitable, Callable
from contextlib import aclosing
import re

from app import bailian, bilibili, user_models

_CHUNK_CHARS = 12_000
_TIME = re.compile(r"\[(?:[0-9]{2}:)?[0-9]{2}:[0-9]{2}\]")
_CUE = re.compile(r"^\[[0-9]{2}:[0-5][0-9]:[0-5][0-9]\](?=[ \t])", re.M)
_EMPTY = "模型未返回笔记内容，请重试。"


def _split(text: str) -> list[str]:
    """Prefer whole timed cues. Split oversized cues at paragraphs, sentences or finally characters."""
    parts = []
    start = 0
    while len(text) - start > _CHUNK_CHARS:
        # Pack whole cues whenever possible, including a short cue followed by a long one.
        upper = start + _CHUNK_CHARS
        # Include the entire marker in the search even when it straddles the window boundary.
        cut = max((m.start() for m in _CUE.finditer(text, start + 1, upper + 11)), default=0)
        if not cut:
            lower = start + _CHUNK_CHARS // 2
            upper = min(upper, len(text) - _CHUNK_CHARS // 4)
            cut = text.rfind("\n", lower - 1, upper) + 1
            if not cut:
                cut = max(text.rfind(c, lower - 1, upper) for c in "。！？.!? ") + 1
        end = cut or upper
        parts.append(text[start:end])
        start = end
    parts.append(text[start:])
    return parts


def _filter_times(markdown: str, allowed: set[str]) -> str:
    # Playback links must come from real cue starts, even when the model guesses a time.
    def verified(match: re.Match) -> str:
        stamp = match[0] if len(match[0]) == 10 else "[00:" + match[0][1:]
        return stamp if stamp in allowed else ""

    result = _TIME.sub(verified, markdown).strip()
    if not result or (result.startswith("# ") and "\n" not in result):
        raise bailian.GenerationError(_EMPTY)
    return result


def _chapter(markdown: str, anchor: str, index: int) -> str:
    first, _, rest = markdown.partition("\n")
    title = ""
    if first.startswith("# "):
        title = _TIME.sub("", first[2:]).strip()
        markdown = rest.strip()
    heading = " ".join(filter(None, [anchor, title or f"第 {index} 章"]))
    # Keep the chapter hierarchy without rewriting comments in code examples.
    lines = markdown.split("\n")
    fence = ""
    for i, line in enumerate(lines):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        else:
            lines[i] = re.sub(r"^#{1,2}(?=[ \t])", "###", line)
    return f"## {heading}\n\n" + "\n".join(lines)


def _overview_material(chapters: list[str]) -> str:
    """Reserve room for every chapter's title and lead, even for very verbose drafts."""
    if sum(map(len, chapters)) + 2 * (len(chapters) - 1) <= _CHUNK_CHARS:
        return "\n\n".join(chapters)
    budget = _CHUNK_CHARS // len(chapters) - 2
    excerpts = []
    for chapter in chapters:
        if len(chapter) > budget:
            end = chapter.rfind("\n", budget // 2, budget - 1)
            chapter = chapter[:end if end > 0 else budget - 1] + "…"
        excerpts.append(chapter)
    return "\n\n".join(excerpts)


async def generate(
    text: str, *, config: user_models.ModelConfig, template: str, instructions: str, note_type: str, brief: bool,
    progress: Callable[[str], Awaitable[None]], record_usage: Callable[[dict | None], Awaitable[None]],
    completed: dict[int, str] | None = None,
    on_chapter: Callable[[int, str], Awaitable[None]] | None = None,
) -> str:
    async def complete(source: str, requirements: str) -> str:
        stream = bailian.stream(
            api_key=config.api_key, model=config.model, base_url=config.base_url,
            text=source, template=template, instructions=requirements,
        )
        chunks = []
        async with aclosing(stream):
            async for event in stream:
                if event["type"] == "delta":
                    chunks.append(event["text"])
                elif event["type"] == "done":
                    await record_usage(event["usage"])
                    break
            else:
                raise bailian.GenerationError("生成中断，未保存不完整的笔记，请重试。")
        markdown = "".join(chunks)
        if not markdown.strip():
            raise bailian.GenerationError(_EMPTY)
        if config.api_key and config.api_key in markdown:
            raise bailian.GenerationError("模型返回的内容异常，请重试。")
        return markdown

    if not text.strip() or len(text) > bilibili.MAX_TRANSCRIPT_CHARS:
        raise bilibili.VideoError(f"视频文字为空或超过 {bilibili.MAX_TRANSCRIPT_CHARS:,} 字符。")
    if len(text) <= _CHUNK_CHARS:
        draft = await complete(text, instructions)
        return _filter_times(draft, set(_CUE.findall(text))) if _TIME.search(draft) else draft

    parts = _split(text)
    chapters = []
    offset = 0
    last_time = ""
    detail = (
        "只写本段最重要的结论和证据，不超过 200 字。" if brief else
        "先在首段用 150 字以内概括本章的结论与关键依据，再按模板展开细节，保留数据、例子与适用条件。"
        "正文使用三级或更深的标题，省略全片摘要、目录和课后自测。"
    )
    for index, part in enumerate(parts, 1):
        # Match against the original lines. A hard cut before an inline time cannot create a cue.
        times = _CUE.findall(text, offset, offset + len(part))
        anchor = times[0] if times and (_CUE.match(text, offset) or not last_time) else last_time
        offset += len(part)
        if times:
            last_time = times[-1]
        if completed and index in completed:
            chapters.append(completed[index])
            continue
        await progress(f"正在整理第 {index} / {len(parts)} 段")
        draft = await complete(
            part, f"{instructions}\n这是长视频的第 {index}/{len(parts)} 段。"
            f"按「{note_type}」整理本段。首行用「# 具体章名」，章名不超过 40 字。{detail}",
        )
        chapter = _chapter(_filter_times(draft, set(times) | {anchor}), anchor, index)
        if on_chapter:
            await on_chapter(index, chapter)
        chapters.append(chapter)

    await progress("正在整合各段要点并去重")
    material = _overview_material(chapters)
    goal = (
        "正文不超过 200 字，只给出核心结论和最多三个关键依据，不逐章回顾。" if brief else
        "用「## 摘要」概括全片主旨、关键依据和结论，并保留模板要求的全片内容，如课后自测。"
        "各章详细笔记将在下方自动附上，不要复述章节或输出目录。"
    )
    summary = await complete(
        material, f"{instructions}\n原文是按时间排列的各章笔记或提要，请整合为一篇「{note_type}」。"
        f"首行是全片标题，合并重复观点，保留不同条件、例外及分歧。{goal}",
    )
    summary = _filter_times(summary, set(_TIME.findall(material)))
    return summary if brief else "\n\n".join([summary, *chapters])
