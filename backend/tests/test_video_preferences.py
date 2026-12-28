"""V3 account preferences, local layout, and legacy cache separation."""

from unittest.mock import Mock

import pytest

from app import bailian, long_notes, note_layout, video_cache, video_jobs
from app.video_preferences import WritingStyle

PATH = "/api/video-preferences"
ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}


def test_preferences_are_private_versioned_and_have_no_free_text_fields(clients):
    alice, bob, guest = clients
    assert guest.get(PATH, headers=ALICE).status_code == 401
    assert alice.get(PATH).status_code == 422
    assert alice.get(PATH, headers=BOB).status_code == 409
    initial = alice.get(PATH, headers=ALICE).json()
    assert initial == {"revision": 0, "detail": "standard", "writing": WritingStyle().model_dump()}
    data = {**initial, "detail": "detailed", "writing": {**initial["writing"], "layout": "textbook", "timestamps": True}}
    assert alice.put(PATH, headers=BOB, json=data).status_code == 409
    for extra in ({"tables": "abc"}, {"summary": "true"}, {"prompt": "private-extra"}):
        bad = alice.put(PATH, headers=ALICE, json={**data, "writing": extra})
        assert bad.status_code == 422 and "private-extra" not in bad.text
    saved = alice.put(PATH, headers=ALICE, json=data)
    assert saved.status_code == 200 and saved.json() == {**data, "revision": 1}
    assert alice.put(PATH, headers=ALICE, json=initial).status_code == 409
    assert alice.get(PATH, headers=ALICE).json() == saved.json()
    assert bob.get(PATH, headers=BOB).json() == initial


def test_every_writer_choice_varies_the_v3_key_and_older_jobs_keep_their_cache():
    def key(version, style=None, depth="standard"):
        return video_cache.preset_key("course", "课程笔记", "按知识点", depth, version, style)

    assert len({key(1), key(2), key(3), key(3, depth="detailed")}) == 4
    assert key(3) == key(3, WritingStyle())
    changes = {"layout": "compact", "tables": "avoid", "explain_terms": False, "annotate_code": True,
               "keep_examples": False, "summary": False, "conclusion": False, "timestamps": True}
    assert changes.keys() == WritingStyle.model_fields.keys()
    for name, value in changes.items():
        style = WritingStyle(**{name: value})
        assert key(3, style) != key(3)
        assert key(1, style) == key(1) and key(2, style) == key(2)
    old = video_jobs.VideoInput(url="https://www.bilibili.com/video/BV1xx411c7mD/",
                                template_id="course", template="学习", note_type="课程笔记")
    assert old.prompt_version == 1 and old.style is None


def test_v3_prompt_respects_the_chosen_layout_and_short_form(monkeypatch):
    style = WritingStyle(layout="textbook", tables="avoid", explain_terms=False, annotate_code=True,
                         keep_examples=False, summary=False, conclusion=False)
    rules = long_notes.writing_instructions("特别要求", "detailed", 3, brief=False, style=style)
    for word in ("教材式", "尽量不用表格", "原样保留", "注释", "相似案例合并", "不写开头摘要", "省略结尾总结", "详细", "特别要求"):
        assert word in rules
    brief = long_notes.writing_instructions("", "concise", 3, brief=True)
    assert "不单列摘要和总结" in brief and "100 字" in brief
    call = Mock()
    monkeypatch.setattr(bailian, "_completion", call)
    for enabled in [False, True]:
        bailian.stream(api_key="fake", text="正文", template="模板", instructions=rules, custom_layout=enabled)
        prompt = call.call_args.args[3]
        assert ("必须用带表头" in prompt) != enabled
        assert "{{content}}" in prompt and "{tables}" not in prompt


@pytest.mark.parametrize("timestamps", [False, True])
def test_v3_repairs_only_safe_layout_issues_and_uses_real_cues(timestamps):
    text = "[00:00:03] 大型团队合并代码\n[00:01:03] 独立功能分支\n[00:01:30] 大型团队"
    duplicate = "同一段足够长的文字只有在完整重复时才需要合并，不能随意将不同观点当成相同。"
    code = "~~~md\n# 示例 [01:02:03]\n| - | - |\n~~~"
    draft = ("# 课程\n#### 独立功能分支 [00:00:00]\n\n" + duplicate + "\n\n" + duplicate +
             "\n\n| 名称 | 值 |\n| :- | -: |\n| A | B |\n## 大型团队\n\n内容\n\n" + code)
    result = note_layout.finish_layout(note_layout.format_note(draft), text, WritingStyle(timestamps=timestamps))
    assert "## 独立功能分支" in result and "####" not in result and "[00:00:00]" not in result
    assert ("## 独立功能分支 [00:01:03]" in result) == timestamps
    assert "## 大型团队 [" not in result
    assert result.count(duplicate) == 1
    assert "| :--- | ---: |" in result and code in result
