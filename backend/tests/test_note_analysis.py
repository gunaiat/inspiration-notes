"""Exercise read-only AI reviews and mind maps without a model or user database."""

from contextlib import closing
import json

import pytest

from app import ai_usage, bailian, bilibili, note_analysis, note_chat, note_sources
from app.database import connect

ALICE = {"X-Expected-Account": "alice@example.com", "X-Expected-Model-Version": "0"}
BOB = {**ALICE, "X-Expected-Account": "bob@example.com"}
SECRET = "offline-test-only"
URL = "https://www.bilibili.com/video/BV1xx411c7mD/"
LINK = f"视频来源：<{URL}>"
BODY = "## 本地分支\n\n  只在 main 上开发。\n\n检查状态。\n再次检查状态。"
TRANSCRIPT = "[00:00:01] 从 develop 创建功能分支。\n[00:00:05] 检查状态。"
FIX = {"kind": "inaccurate", "original": "  只在 main 上开发。", "replacement": "  从 develop 创建功能分支。",
       "evidence": "从 develop 创建功能分支。", "reason": "起点分支与原文不符。"}
DELETE = {"kind": "duplicate", "original": "再次检查状态。", "replacement": "",
          "reason": "上文已经提及。", "evidence": "检查状态。"}
POINT = {"section": 0, "label": "在功能分支开发"}


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", SECRET)
    data = {"calls": []}

    async def completion(key, model, base_url, prompt, payload, max_tokens):
        data["calls"].append((key, model, base_url, payload))
        reply = data.get("reply", {"suggestions": [FIX, DELETE]} if "transcript" in payload else {"points": [POINT]})
        yield {"type": "delta", "text": "```json\n"}
        yield {"type": "delta", "text": json.dumps(reply) + "\n```"}
        if hook := data.get("during"):
            hook()
        if not data.get("interrupt"):
            yield {"type": "done", "usage": {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10}}

    monkeypatch.setattr(bailian, "_completion", completion)
    return data


def create(client, body=BODY, transcript=TRANSCRIPT):
    note = client.post("/api/notes", headers=ALICE, json={
        "title": "私有标题", "content": LINK + "\n\n" + body if transcript else body,
    }).json()
    if transcript:
        with closing(connect()) as db, db:
            owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (note["id"],)).fetchone()[0]
            video = bilibili.Video("私有视频", URL, 20)
            note_sources.save(db, owner, note["id"], video, transcript, "asr", "course")
    path = "/api/notes/" + note["id"]
    return path, {"expected_updated_at": note["updated_at"]}


def test_review_returns_only_grounded_non_overlapping_corrections_without_writing(clients, provider):
    alice, bob, _ = clients
    path, params = create(alice)
    original = alice.get(path).json()
    provider["reply"] = {"suggestions": [
        FIX, {**FIX, "kind": "logic", "original": "只在 main"},  # overlaps
        {**FIX, "original": "检查状态。"},  # ambiguous
        {**FIX, "original": LINK}, {**FIX, "original": "本地分支", "evidence": "虚构引文"}, DELETE,
    ]}
    response = alice.post(path + "/review", headers=ALICE, json={**params, "expected_source_version": 0})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"suggestions": [FIX, DELETE], "partial": False, "discarded": 4}
    assert alice.get(path).json() == original
    assert alice.get(path + "/source", headers=ALICE).json()["transcript"] == TRANSCRIPT
    assert len(provider["calls"]) == 1
    assert provider["calls"][0][3] == {"note": "\n" + BODY, "transcript": TRANSCRIPT, "partial": False}
    usage = alice.get("/api/ai/status").json()
    assert usage["calls"] == usage["metered_calls"] == 1 and usage["total_tokens"] == 10
    assert bob.get("/api/ai/status").json()["calls"] == 0


def test_review_reads_corrected_captions_and_distinguishes_no_findings_from_invalid_output(clients, provider):
    alice = clients[0]
    path, params = create(alice)
    source = alice.patch(path + "/source", headers=ALICE, json={
        "expected_version": 0, "index": 0, "text": "只在 main 上开发。",
    }).json()
    for version, status in [(0, 409), (1, 502)]:
        provider["reply"] = {"suggestions": [FIX]}
        res = alice.post(path + "/review", headers=ALICE, json={**params, "expected_source_version": version})
        assert res.status_code == status
        assert FIX["evidence"] not in res.text
    provider["reply"] = {"suggestions": []}
    res = alice.post(path + "/review", headers=ALICE, json={**params, "expected_source_version": 1})
    assert res.json() == {"suggestions": [], "partial": False, "discarded": 0}
    assert len(provider["calls"]) == 2
    assert all(call[3]["transcript"] == source["transcript"] for call in provider["calls"])


def test_mind_map_uses_only_body_and_indexed_headings_and_supports_no_headings(clients, provider):
    alice = clients[0]
    path, params = create(alice)
    response = alice.post(path + "/mindmap", headers=ALICE, json={**params, "headings": ["本地分支"]})
    assert response.json() == {"points": [POINT], "partial": False}
    assert response.headers["cache-control"] == "no-store"
    assert provider["calls"][0][3] == {"note": "\n" + BODY, "headings": [(0, "本地分支")], "partial": False}
    path, params = create(alice, "无标题段落", None)
    provider["reply"] = {"points": [{**POINT, "section": -1}]}
    response = alice.post(path + "/mindmap", headers=ALICE, json={**params, "headings": []})
    assert response.json() == {**provider["reply"], "partial": False}
    assert alice.post(path + "/review", headers=ALICE, json={**params, "expected_source_version": 0}).status_code == 422
    assert len(provider["calls"]) == 2


@pytest.mark.parametrize("headings", [
    [], ["第一章"], ["第二章", "第一章"], ["第一章", "额外章节"], ["第一章", "第二章", "代码里的假标题"],
    ["第一章", "第二章", "第一章"], ["第一章", "只是一个段落"],
])
def test_tampered_map_outline_is_rejected_before_billing(clients, provider, headings):
    alice = clients[0]
    body = "## 第一章\n\n只是一个段落\n\n第二章\n---\n\n~~~md\n## 代码里的假标题\n~~~"
    path, params = create(alice, body)
    response = alice.post(path + "/mindmap", headers=ALICE, json={**params, "headings": headings})
    assert response.status_code == 409 and "目录" in response.json()["detail"]
    assert not provider["calls"] and alice.get("/api/ai/status").json()["calls"] == 0


def test_outline_matches_rendered_text_and_preserves_repeated_headings(clients, provider):
    body = (
        "# **Git** 与 [分支][ref] &amp; `diff` #\r\n\r\n"
        "> ## 例子\r\n\r\n    ## 缩进代码\r\n\r\n"
        "~~例子~~\r\n===\r\n\r\n## ![示意图](image.png) <em>说明</em>\r\n\r\n"
        "##\r\n\r\n[ref]: https://example.com/"
    )
    alice = clients[0]
    path, params = create(alice, body)
    headings = ["Git 与 分支 & diff", "例子", "例子", "示意图 说明"]
    provider["reply"] = {"points": [{**POINT, "section": 2}]}
    response = alice.post(path + "/mindmap", headers=ALICE, json={**params, "headings": headings})
    assert response.status_code == 200
    assert provider["calls"][0][3]["headings"] == list(enumerate(headings))
    assert response.json()["points"][0]["section"] == 2


def test_map_accepts_rendered_playback_times_but_never_forwards_client_titles(clients, provider):
    alice = clients[0]
    path, params = create(alice, "## 分支 [00:00:07]\n\n## 合并 [01:09]")
    response = alice.post(path + "/mindmap", headers=ALICE, json={**params, "headings": ["分支 00:00:08", "合并 01:09"]})
    assert response.status_code == 409 and not provider["calls"]
    response = alice.post(path + "/mindmap", headers=ALICE, json={**params, "headings": ["分支 00:00:07", "合并 01:09"]})
    assert response.status_code == 200
    assert provider["calls"][0][3]["headings"] == [(0, "分支 [00:00:07]"), (1, "合并 [01:09]")]


def test_map_checks_the_saved_revision_again_after_outline_parsing(clients, provider, monkeypatch):
    alice = clients[0]
    path, params = create(alice)
    parse = note_analysis._saved_headings

    def update_during_parse(body):
        with closing(connect()) as db, db:
            db.execute("UPDATE notes SET updated_at='newer' WHERE id=?", (path.split("/")[-1],))
        return parse(body)

    monkeypatch.setattr(note_analysis, "_saved_headings", update_during_parse)
    response = alice.post(path + "/mindmap", headers=ALICE, json={**params, "headings": ["本地分支"]})
    assert response.status_code == 409
    assert not provider["calls"] and alice.get("/api/ai/status").json()["calls"] == 0


def test_map_checks_long_outline_before_truncating_for_model():
    titles = [f"章节 {i}" for i in range(1001)]
    titles[0] = "🐳" * 201
    body = "\n".join("## " + title for title in titles)
    sample = [titles[round(i * 1000 / 499)][:200] for i in range(500)]
    request = note_analysis.MapRequest(expected_updated_at="v", headings=sample)
    data = note_analysis._context(body, "", request).payload
    assert data["partial"]
    assert data["headings"][0] == (0, "🐳" * 16)
    assert data["headings"][-1] == (499, "章节 1000")
    request.headings[0] = "🐳" * 199 + "假"
    with pytest.raises(note_analysis.HTTPException) as error:
        note_analysis._context(body, "", request)
    assert error.value.status_code == 409


@pytest.mark.parametrize(("route", "options"), [("/review", {"expected_source_version": 0}),
                                                ("/mindmap", {"headings": ["本地分支"]})])
def test_private_inputs_revisions_and_quota_are_checked_before_calling(clients, provider, route, options):
    alice, bob, guest = clients
    path, params = create(alice)
    body = {**params, **options}
    for client, headers, code in [
        (guest, ALICE, 401), (bob, BOB, 404), (alice, BOB, 409),
        (alice, {"X-Expected-Model-Version": "0"}, 422), (alice, {"X-Expected-Account": "alice@example.com"}, 422),
        (alice, {**ALICE, "Origin": "https://example.com"}, 403),
        (alice, {**ALICE, "X-Expected-Model-Version": "1"}, 409),
    ]:
        assert client.post(path + route, headers=headers, json=body).status_code == code
    assert alice.post(path + route, headers=ALICE, json={**body, "expected_updated_at": "old"}).status_code == 409
    invalid = [{"transcript": SECRET}, {"expected_source_version": True}, {"headings": [" "]}]
    for change in invalid:
        response = alice.post(path + route, headers=ALICE, json={**body, **change})
        assert response.status_code == 422 and SECRET not in response.text
    with closing(connect()) as db, db:
        owner, note_id = db.execute("SELECT owner_id,id FROM notes").fetchone()
        ai_usage.ensure_tables(db)
        ai_usage.set_limit(db, owner, 0)
    key = (owner, "analysis:" + note_id)
    note_chat._reserve(key)
    try:
        assert alice.post(path + route, headers=ALICE, json=body).status_code == 409
    finally:
        note_chat._release(key)
    assert alice.post(path + route, headers=ALICE, json=body).status_code == 429
    assert not note_chat._active and not provider["calls"]
    assert alice.get("/api/ai/status").json()["calls"] == 0


@pytest.mark.parametrize("change", ["note", "source", "interrupt"])
def test_stale_or_interrupted_results_are_never_returned(clients, provider, change):
    alice = clients[0]
    path, params = create(alice)

    def update():
        with closing(connect()) as db, db:
            if change == "note":
                db.execute("UPDATE notes SET updated_at='changed'")
            elif change == "source":
                db.execute("UPDATE note_sources SET version=version+1")

    provider.update(during=update, interrupt=change == "interrupt")
    result = alice.post(path + "/review", headers=ALICE, json={**params, "expected_source_version": 0})
    assert result.status_code == (502 if change == "interrupt" else 409)
    assert FIX["evidence"] not in result.text and not note_chat._active
    assert alice.get("/api/ai/status").json()["calls"] == 1


def test_personal_model_and_missing_configuration(clients, monkeypatch, provider):
    alice = clients[0]
    path, params = create(alice)
    payload = {**params, "headings": ["本地分支"]}
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    assert alice.post(path + "/mindmap", headers=ALICE, json=payload).status_code == 503
    assert not provider["calls"]
    personal = {"version": 0, "enabled": True, "provider": "custom", "base_url": "https://example.com/v1",
                "model": "personal-model", "api_key": SECRET}
    assert alice.put("/api/me/model", headers=ALICE, json=personal).is_success
    headers = {**ALICE, "X-Expected-Model-Version": "1"}
    response = alice.post(path + "/mindmap", headers=headers, json=payload)
    assert response.is_success and SECRET not in response.text
    assert provider["calls"][0][:3] == (SECRET, personal["model"], personal["base_url"])


def test_long_inputs_preserve_start_and_end_within_budget():
    content = "开头" + "笔记" * 30_000 + "结尾"
    transcript = "甲" + "字幕" * 80_000 + "乙"
    review = note_analysis.ReviewRequest(expected_updated_at="v", expected_source_version=0)
    data = note_analysis._context(content, transcript, review).payload
    assert data["partial"] and len(data["note"]) + len(data["transcript"]) <= 32_000
    assert data["note"].startswith("开头") and data["note"].endswith("结尾")
    assert data["transcript"].startswith("甲") and data["transcript"].endswith("乙")
    mapping = note_analysis.MapRequest(expected_updated_at="v", headings=["标题" * 100] * 500)
    content = "开头\n\n" + ("## " + "标题" * 100 + "\n") * 500 + "\n结尾"
    data = note_analysis._context(content, "", mapping).payload
    assert data["partial"] and len(data["note"]) + sum(len(title) for _, title in data["headings"]) <= 32_000
    assert data["headings"][-1][0] == 499
    assert data["note"].startswith("开头") and data["note"].endswith("结尾")


def test_review_must_match_both_the_excerpt_and_the_full_document():
    request = note_analysis.ReviewRequest(expected_updated_at="v", expected_source_version=0)
    # The second copy of the target and the evidence are both outside the eight excerpts.
    text = FIX["original"] + "a" * 4000 + FIX["original"] + "b" * 60_000
    captions = "a" * 4000 + FIX["evidence"] + "b" * 60_000
    hidden_match = note_analysis._context(text, TRANSCRIPT, request)
    hidden_quote = note_analysis._context(BODY, captions, request)
    assert hidden_match.payload["note"].count(FIX["original"]) == 1
    assert FIX["evidence"] not in hidden_quote.payload["transcript"]
    for context in [hidden_match, hidden_quote]:
        with pytest.raises(note_analysis.HTTPException) as error:
            note_analysis._decode(json.dumps({"suggestions": [FIX]}), context)
        assert error.value.status_code == 502


def test_invalid_response_cannot_overwrite_findings():
    request = note_analysis.ReviewRequest(expected_updated_at="v", expected_source_version=0)
    with pytest.raises(note_analysis.HTTPException) as error:
        note_analysis._decode('{"suggestions":[{}],"suggestions":[]}', note_analysis._context(BODY, TRANSCRIPT, request))
    assert error.value.status_code == 502


@pytest.mark.parametrize("row", [
    {**FIX, "kind": "other"}, {**FIX, "replacement": ""}, {**FIX, "original": "失配"},
    {**FIX, "evidence": "[00:00:01]"}, {**FIX, "original": "检查状态。"},
    {**FIX, "evidence": "从develop创建功能分支。"}, {**FIX, "reason": " "},
    {**FIX, "replacement": LINK}, {**FIX, "original": LINK}, {**FIX, "replacement": FIX["original"]},
    {**DELETE, "original": BODY},
])
def test_invalid_corrections_cannot_pass_as_a_clean_report(row):
    request = note_analysis.ReviewRequest(expected_updated_at="v", expected_source_version=0)
    context = note_analysis._context(LINK + "\n" + BODY, TRANSCRIPT, request)
    with pytest.raises(note_analysis.HTTPException) as error:
        note_analysis._decode(json.dumps({"suggestions": [row]}), context)
    assert error.value.status_code == 502


@pytest.mark.parametrize("reply", [
    "truncated", "{}", "[]", '{"points":[{"section":0,"label":"\\ud800"}]}',
    *[json.dumps({"points": rows}) for rows in [
        [], [POINT, POINT], [{**POINT, "section": True}], [{**POINT, "section": -1}], [{**POINT, "section": 1}],
        [{**POINT, "label": " "}], [{**POINT, "label": "a\nb"}], [{**POINT, "label": "长" * 81}],
    ]],
])
def test_invalid_points_are_never_assigned_to_a_section(reply):
    request = note_analysis.MapRequest(expected_updated_at="v", headings=["本地分支"])
    with pytest.raises(note_analysis.HTTPException) as error:
        note_analysis._decode(reply, note_analysis._context(BODY, "", request))
    assert error.value.status_code == 502
