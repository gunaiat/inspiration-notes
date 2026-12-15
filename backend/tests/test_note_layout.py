"""Generated note layout without sending data to a model."""

import pytest

from app import bailian
from app.note_layout import format_note


@pytest.mark.parametrize("heading", [
    "## 方案选择 [00:03:27]", "## [00:00:00] 方案选择", "## 方案选择（00：03：27）",
    "## 方案选择 【03:27】", "## 00:03:27 - 方案选择", "## 方案选择 00：00：00",
    "## 方案选择 [03:27](https://example.com/?t=207)", "## 方案选择 [00:00:00–00:04:00]",
])
def test_remove_video_markers_without_altering_prose_or_inline_code(heading):
    body = "会议在 15:00 开始，日志时间为 12:34:56，格式示例 `[00:00:01]`。"
    assert format_note("# [00:00:00] 标题\n" + heading + "\n[00:01:02] " + body) == (
        "# 标题\n\n## 方案选择\n\n" + body
    )


def test_unambiguous_comparisons_get_a_table_and_unrelated_bullets_remain_in_order():
    markdown = """## 服务对比 [00:00:02]
- 延迟：服务 A 低，服务 B 高，服务 C 中。
- 费用：服务 A 按次收费；服务 B 按月收费；服务 C 免费。
- 部署：服务 A 可自建，其他两种均为托管。
## 结论
选择时注意成本。
- 先估算用量
- 再验证延迟"""
    result = format_note(markdown)
    assert result == """## 服务对比

| 维度 | 服务 A | 服务 B | 服务 C |
| --- | --- | --- | --- |
| 延迟 | 低 | 高 | 中 |
| 费用 | 按次收费 | 按月收费 | 免费 |

- 部署：服务 A 可自建，其他两种均为托管。

## 结论

选择时注意成本。

- 先估算用量
- 再验证延迟"""
    assert format_note(result) == result


def test_existing_table_code_and_ambiguous_lists_are_not_rewritten():
    table = "| 属性 | A | B |\n| :--- | ---: | ---: |\n| 延迟 | 8 | 10 |"
    code = "```md\n## 示例 [00:00:04]\n- 一: A x，B y\n- 二: A y，B x\n```"
    choices = "- 速度：A 快，B 慢\n- 价格：B 便宜，A 贵"
    markdown = f"## 对比\n{choices}\n{table}\n{code}"
    assert format_note(markdown) == f"## 对比\n\n{choices}\n\n{table}\n\n{code}"


def test_empty_draft_after_removing_cues_is_not_a_note():
    with pytest.raises(bailian.GenerationError):
        format_note("# 空标题\n[00:00:00]")
