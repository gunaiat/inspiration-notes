"""Generate one video note, reusing validated chapters from an interrupted task."""

from collections.abc import Awaitable, Callable
from contextlib import aclosing
import re

from app import bailian, bilibili, user_models
from app.note_layout import format_note, finish_layout
from app.video_preferences import WritingStyle

_CHUNK_CHARS = 12_000
_CUE = re.compile(r"^\[[0-9]{2}:[0-5][0-9]:[0-5][0-9]\][ \t]", re.M)
_EMPTY = "模型未返回笔记内容，请重试。"

_DEPTH = {
    "concise": "简洁：优先保留能改变结论的事实、数字与限定条件。每节聚焦一个结论和最有用的证据，合并同义例子。",
    "standard": "标准：每节交代关键观点、依据和一个有代表性的例子。论证依赖具体数据时保留数值和单位。",
    "detailed": "详细：还原核心观点和论证过程，保留具体例子、关键数据与单位、操作顺序、限制和注意事项。",
    "deep": "深入：逐层还原前提、推理、反例和适用边界。保留原文中的关键数据、操作细节和典型案例，说明案例如何支撑结论。",
}
_EDITORIAL = (
    "按模板组织内容，原文支持时用短段引出问题，用小标题区分观点，比较多个对象时用表格，步骤用有序列表。"
    "用 Markdown 引用块突出原文中确有其句的关键原话。代码用带语言的围栏代码块，不得编造代码、引用、人物或数值。"
    "写完后静默检查各主题的关键事实、案例、数字和例外是否有遗漏，核对数字单位和前提，去掉重复段落。只返回成稿。"
)


def writing_instructions(extra: str, detail: str, version: int, *, brief: bool, style: WritingStyle | None = None) -> str:
    """Version 1 standard reproduces the previous writing instructions."""
    rules = [_EDITORIAL] if version == 2 else []
    if version == 3:
        rules.append((style or WritingStyle()).requirements(brief))
    if detail != "standard" or version >= 2:
        rules.append(_DEPTH[detail])
        if brief:
            rules.append("精华速读本次压缩至 100 字以内。" if detail == "concise"
                         else "精华速读以 200 字为上限。深入时优先增加证据密度。")
    return "\n".join(filter(None, [*rules, extra]))


def _distinct_chapters(chapters: list[str]) -> list[str]:
    """Remove repeated prose across chapters, leaving tables, lists and code intact."""
    seen: set[str] = set()
    result = []
    for chapter in chapters:
        blocks = chapter.split("\n\n")
        # Keep a chapter with fenced code verbatim, including blank lines in the code.
        if re.search(r"^ {0,3}(```|~~~)", chapter, re.M):
            result.append(chapter)
            continue
        kept, headings = [], []
        for block in blocks:
            if match := re.fullmatch(r"(#{1,6}) .+", block):
                # Flush the heading chain only when its section retains content.
                level = len(match[1])
                headings = [(depth, h) for depth, h in headings if depth < level]
                headings.append((level, block))
                continue
            if (len(block) >= 32 and "\n" not in block and block[0].isalpha()
                    and "|" not in block and not block.endswith(("：", ":")) and block in seen):
                continue
            kept.extend(h for _, h in headings)
            headings.clear()
            kept.append(block)
        seen.update(blocks)
        if kept:
            result.append("\n\n".join(kept))
    return result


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
    progress: Callable[[int, int], Awaitable[None]], record_usage: Callable[[dict | None], Awaitable[None]],
    completed: dict[int, str] | None = None,
    on_chapter: Callable[[int, str], Awaitable[None]] | None = None,
    concise: bool = False, style: WritingStyle | None = None,
) -> str:
    pivot = style is None or style.tables != "avoid"

    async def complete(source: str, requirements: str) -> str:
        stream = bailian.stream(
            api_key=config.api_key, model=config.model, base_url=config.base_url,
            text=source, template=template, instructions=requirements,
            **({"custom_layout": True} if style else {}),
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
        note = format_note(await complete(_CUE.sub("", text), instructions), pivot=pivot)
        return finish_layout(note, text, style) if style else note

    parts = _split(text)
    chapters = []
    limit = 100 if concise else 200
    detail = (
        f"只写本段最重要的结论和证据，不超过 {limit} 字。" if brief else
        "先在首段用 150 字以内概括本章的结论与关键依据，再按模板展开细节，保留数据、例子与适用条件。"
        "正文使用三级或更深的标题，省略全片摘要、目录和课后自测。"
    )
    for index, part in enumerate(parts, 1):
        if completed and index in completed:
            chapters.append(format_note(completed[index], pivot=pivot))
            continue
        await progress(index - 1, len(parts))
        draft = await complete(
            _CUE.sub("", part), f"{instructions}\n这是长视频的第 {index}/{len(parts)} 段。"
            f"按「{note_type}」整理本段。首行用「# 具体章名」，章名不超过 40 字。{detail}"
            + ("此处仅整理本章，开头摘要与结尾总结留给整合步骤。" if style else ""),
        )
        chapter = format_note(draft, chapter=index, pivot=pivot)
        if on_chapter:
            await on_chapter(index, chapter)
        chapters.append(chapter)

    await progress(len(parts), len(parts))
    chapters = _distinct_chapters(chapters) or chapters
    material = _overview_material(chapters)
    goal = (
        f"正文不超过 {limit} 字，只给出核心结论和最多三个关键依据，不逐章回顾。" if brief else
        "用「## 摘要」概括全片主旨、关键依据和结论，并保留模板要求的全片内容，如课后自测。"
        "各章详细笔记将在下方自动附上，不要复述章节或输出目录。"
    )
    if style and not brief:
        goal = (
            ("用「## 摘要」概括全片主旨与关键依据。" if style.summary else "不写开头摘要。")
            + "保留模板要求的全片内容，如课后自测。各章笔记将自动插入标题或摘要后，不复述各章或输出目录。"
            + ("以「## 总结」收束全文。" if style.conclusion else "省略结尾总结。")
            + "如果没有需要整合的全片内容，可以只返回标题。"
        )
    summary = await complete(
        material, f"{instructions}\n原文是按时间排列的各章笔记或提要，请整合为一篇「{note_type}」。"
        f"首行是全片标题，合并重复观点，保留不同条件、例外及分歧。{goal}",
    )
    summary = format_note(summary, pivot=pivot, allow_title=bool(style and not brief))
    if style:
        if brief:
            return finish_layout(summary, text, style)
        # Keep review questions and the conclusion after the chapter bodies.
        before, after = split_overview(summary)
        note = "\n\n".join(filter(None, [before, *chapters, after]))
        return finish_layout(note, text, style)
    return summary if brief else "\n\n".join([summary, *chapters])


def split_overview(summary: str) -> tuple[str, str]:
    """Split only unambiguous end matter without splitting fenced Markdown examples."""
    if re.search(r"^ {0,3}(```|~~~)", summary, re.M):
        return summary, ""
    end = re.search(r"^## (?:课后自测|自测题|练习题|参考答案|总结|结论|思考题|思考问题)", summary, re.M)
    if not end:
        return summary, ""
    return summary[:end.start()].rstrip(), summary[end.start():]
