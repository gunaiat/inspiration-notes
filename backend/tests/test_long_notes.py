"""Exercise chapter generation and synthesis without a provider or credentials."""

import asyncio
from unittest.mock import AsyncMock, Mock, call

import pytest

from app import bailian, bilibili, long_notes, user_models
from app.video_preferences import WritingStyle


CONFIG = user_models.ModelConfig("private-test-key", "test-model", "https://example.org/v1", 3)
TEMPLATE = "复习材料\n{{content}}"
REQUIREMENTS = "强调数据"
USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
FIRST = "[00:00:03] 私人字幕" + "甲" * 7000 + "\n"
SECOND = "[01:05:21] " + "乙" * 7000
SOURCE = FIRST + SECOND


@pytest.fixture
def run_note(monkeypatch):
    def run(replies, *, text=SOURCE, note_type="课程笔记", brief=False, progress=None, style=None):
        async def stream(**kwargs):
            content, usage = next(events)
            yield {"type": "delta", "text": content[:4]}
            yield {"type": "delta", "text": content[4:]}
            if usage != "interrupted":
                yield {"type": "done", "usage": usage}

        events = iter(replies)
        monkeypatch.setattr(bailian, "stream", Mock(side_effect=stream))
        run.progress = progress or AsyncMock()
        run.usage = AsyncMock()
        return asyncio.run(long_notes.generate(
            text, config=CONFIG, template=TEMPLATE, instructions=REQUIREMENTS, note_type=note_type, brief=brief,
            progress=run.progress, record_usage=run.usage, style=style,
        ))

    return run


def test_v3_long_overview_places_the_conclusion_after_chapters(run_note):
    chapters = [("# 分支\n分支要点。", USAGE), ("# 合并\n合并要点。", USAGE)]
    overview = "# 总标题\n## 摘要\n摘要内容。\n## 课后自测\n思考题。\n## 总结\n总结内容。"
    result = run_note([*chapters, (overview, USAGE)], style=WritingStyle())
    assert result.startswith("# 总标题\n\n## 摘要")
    assert result.index("## 分支") < result.index("## 合并") < result.index("## 课后自测") < result.index("## 总结")
    result = run_note([*chapters, ("# 仅标题", USAGE)], style=WritingStyle(summary=False, conclusion=False))
    assert result.startswith("# 仅标题\n\n## 分支") and result.endswith("合并要点。")
    assert "省略结尾总结" in bailian.stream.call_args.kwargs["instructions"]


def test_short_input_keeps_original_call_and_separates_blocks(run_note):
    text = "甲" * 12_000
    answer = "# 标题\n\n## 要点\n完整正文。\n"
    assert run_note([(answer, None)], text=text) == "# 标题\n\n## 要点\n\n完整正文。"
    run_note.progress.assert_not_awaited()
    run_note.usage.assert_awaited_once_with(None)
    bailian.stream.assert_called_once_with(
        api_key=CONFIG.api_key, model=CONFIG.model, base_url=CONFIG.base_url,
        text=text, template=TEMPLATE, instructions=REQUIREMENTS,
    )


def test_short_and_long_notes_drop_playback_cues_but_keep_actual_times(run_note):
    draft = "# 概览\n[00:03] 真实起点 [05:33] [00:00:02] 例会在 15:00"
    short = run_note([(draft, USAGE)], text=FIRST)
    long = run_note([(draft, USAGE), ("# 第二章\n细节", USAGE), (draft, USAGE)])
    for note in (short, long):
        assert "真实起点" in note and "15:00" in note and "[00:" not in note
        assert "[05:33]" not in note and "[00:00:02]" not in note


@pytest.mark.parametrize("source", [" \n ", "甲" * 240_001], ids=["empty", "too-long"])
def test_bad_input_never_starts_generation(run_note, source):
    with pytest.raises(bilibili.VideoError):
        run_note([], text=source)
    bailian.stream.assert_not_called()
    run_note.usage.assert_not_awaited()


def test_split_prefers_whole_cues_then_paragraphs_then_sentences():
    assert long_notes._split(FIRST + "另一段\n" + SECOND) == [FIRST + "另一段\n", SECOND]
    for separator in ["\n", "。"]:
        first = "开篇" * 3500 + separator
        last = "后续" * 3500
        assert long_notes._split(first + last) == [first, last]
    for boundary in (5200, 11995, 12000):
        first = "[00:00:00] ".ljust(boundary - 1, "甲") + "\n"
        assert long_notes._split(first + SECOND) == [first, SECOND]


def test_timed_chapters_keep_details_without_sending_cues_or_inserting_time_headings(run_note):
    note = run_note([
        ("# [00:00:09] 现象\n\n## 观察\n[00:00:03] 数据一", USAGE),
        ("# 解释\n[00:00:03] 数据二", None),
        ("# 总题\n\n## 摘要\n[01:05:21] 全片结论 [01:23:00]", USAGE),
    ])
    requests = [c.kwargs for c in bailian.stream.call_args_list]
    assert [request["text"] for request in requests[:-1]] == [FIRST[11:], SECOND[11:]]
    for request in requests:
        assert request["api_key"] == CONFIG.api_key and request["base_url"] == CONFIG.base_url
        assert request["model"] == CONFIG.model and request["template"] == TEMPLATE
        assert REQUIREMENTS in request["instructions"]
        assert CONFIG.api_key not in request["text"] + request["instructions"]
    material = requests[-1]["text"]
    assert all(value in material for value in ("数据一", "数据二")) and "[00:" not in material and "[01:" not in material
    assert "私人字幕" not in material
    assert note.startswith("# 总题\n\n## 摘要\n\n全片结论")
    assert "## 现象\n\n### 观察\n\n数据一" in note
    assert note.endswith("## 解释\n\n数据二")
    assert all(value not in note for value in ("[01:23:00]", "[00:00:09]", "私人字幕", CONFIG.api_key))
    assert run_note.usage.await_args_list == [call(USAGE), call(None), call(USAGE)]
    assert run_note.progress.await_args_list == [
        call("正在整理第 1 / 2 段"), call("正在整理第 2 / 2 段"), call("正在整合各段要点并去重"),
    ]


def test_oversized_cue_strips_time_and_bounds_synthesis_for_every_chapter(run_note):
    source = "[00:00:42] ".ljust(240_000, "甲")
    parts = long_notes._split(source)
    assert "".join(parts) == source
    assert all(0 < len(part) <= 12_000 for part in parts)
    replies = [(f"# 主题{i}\n观点{i}。\n" + "乙" * 2000 + f"细节{i}。", USAGE) for i in range(len(parts))]
    note = run_note([*replies, ("# 标题\n摘要", USAGE)], text=source)
    assert bailian.stream.call_count == run_note.usage.await_count == len(parts) + 1
    assert "".join(c.kwargs["text"] for c in bailian.stream.call_args_list[:-1]) == source[11:]
    material = bailian.stream.call_args.kwargs["text"]
    assert len(material) <= 12_000
    for i in range(len(parts)):
        assert f"## 主题{i}\n" in note and f"细节{i}。" in note
        assert f"观点{i}。" in material


def test_boundary_does_not_promote_inline_time_or_rewrite_fenced_code(run_note):
    source = "[00:03:00] ".ljust(12_000, "甲") + "[00:05:00] " + "乙" * 6000
    example = "~~~python\n# example\nprint(42)\n~~~"
    note = run_note([
        ("# 上篇\n正文", USAGE), (f"# 下篇\n[00:05:00] 演示\n{example}\n## 实验\n结果", USAGE),
        ("# 标题\n摘要", USAGE),
    ], text=source)
    assert "## 下篇" in note and "[00:" not in note
    assert example + "\n\n### 实验\n\n结果" in note


def test_brief_returns_global_summary_only_and_untimed_text_gets_no_fake_links(run_note):
    note = run_note([
        ("# 开篇\n要点甲", USAGE), ("# 结尾\n要点乙", USAGE), ("# 速读\n结论。[00:00:00]", USAGE),
    ], text="文" * 12_001, note_type="精华速读", brief=True)
    assert note == "# 速读\n\n结论。"
    material = bailian.stream.call_args.kwargs["text"]
    assert "要点甲" in material and "要点乙" in material
    assert "200 字" in bailian.stream.call_args.kwargs["instructions"]


@pytest.mark.parametrize(("failed_at", "response", "usage"), [
    (1, "部分结果", "interrupted"), (2, "部分结果", "interrupted"),
    (0, " \n ", USAGE), (1, "# 空章节", USAGE), (2, "# 空摘要", USAGE), (2, CONFIG.api_key, USAGE),
])
def test_unusable_stream_never_returns_partial_success(run_note, failed_at, response, usage):
    replies = [("# 主题\n正文", USAGE)] * failed_at + [(response, usage)]
    with pytest.raises(bailian.GenerationError) as error:
        run_note(replies)
    assert all(value not in str(error.value) for value in ("私人字幕", "部分结果", CONFIG.api_key))
    assert bailian.stream.call_count == failed_at + 1
    assert run_note.usage.await_count == failed_at + (usage != "interrupted")


def test_cancellation_between_sections_stops_before_another_call(run_note):
    report = AsyncMock(side_effect=[None, asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        run_note([("# 主题\n正文", USAGE)], progress=report)
    bailian.stream.assert_called_once()
    run_note.usage.assert_awaited_once_with(USAGE)


def test_deduplication_keeps_different_numbers_nested_sections_and_code():
    repeated = "同一段比较描述中使用了足够长的文本来表达完整的意思，原有比例为 30%。"
    different = repeated.replace("30%", "35%")
    second = f"## 第二章\n\n### 回顾\n\n{repeated}\n\n### 新增\n\n#### 数据\n\n{different}"
    first = f"## 第一章\n\n{repeated}"
    code = f"## 示例\n\n~~~\n\n{repeated}\n\n~~~"
    assert long_notes._distinct_chapters([first, first, second, code]) == [
        first, f"## 第二章\n\n### 新增\n\n#### 数据\n\n{different}", code,
    ]


def test_versioned_depth_instructions_keep_user_requirements_and_brief_limit():
    rules = long_notes.writing_instructions
    assert rules("原文", "standard", 1, brief=False) == "原文"
    assert "反例" in rules("", "deep", 2, brief=False)
    assert "100 字" in rules("", "concise", 2, brief=True)
    assert "200 字" in rules("", "deep", 2, brief=True)
    assert rules("私人要求", "standard", 2, brief=False).endswith("私人要求")
