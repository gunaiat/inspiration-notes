"""Grounded knowledge search and chat use real isolated SQLite users, with no external requests."""

from contextlib import closing
import json

import pytest

from app import ai_usage, bailian, bilibili, knowledge, note_chat, note_sources, organization
from app.database import connect
from app.main import app

ROOT = "/api/knowledge"
SEARCH, ASK, SESSIONS, CATALOG = (f"{ROOT}/{name}" for name in ("search", "ask", "sessions", "catalog"))
ALICE = {"X-Expected-Account": "alice@example.com", "X-Expected-Model-Version": "0"}
BOB = {**ALICE, "X-Expected-Account": "bob@example.com"}
STATUS = "/api/ai/status"
KEY = "test-only-key"


@pytest.fixture(autouse=True)
def calls(monkeypatch):
    recorded = []

    async def stream(**kwargs):
        recorded.append(kwargs)
        yield {"type": "delta", "text": "结论 [1]"}
        yield {"type": "delta", "text": " 与案例 [2] [1] [99]"}
        yield {"type": "done", "usage": {"prompt_tokens": 12, "completion_tokens": 2, "total_tokens": 14}}

    monkeypatch.setenv("DASHSCOPE_API_KEY", KEY)
    monkeypatch.setenv("INSPIRATION_AI_MODEL", "qa-test-model")
    monkeypatch.setattr(bailian, "stream_chat", stream)
    return recorded


def add(client, title, body):
    response = client.post("/api/notes", json={"title": title, "content": body})
    assert response.status_code == 201
    return response.json()


def delete(client, note):
    response = client.delete("/api/notes/" + note["id"], params={"expected_updated_at": note["updated_at"]})
    assert response.status_code == 204


def search(client, question, headers=ALICE, **options):
    response = client.post(SEARCH, headers=headers, json={"question": question, **options})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store", response.text
    return response.json()


def ask(client, question="概括要点", **options):
    response = client.post(ASK, headers=ALICE, json={"question": question, **options})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/x-ndjson"
    assert response.headers["cache-control"] == "no-store"
    return [json.loads(line) for line in response.iter_lines()]


def test_search_matches_chinese_and_technical_terms_in_scope_without_ai(clients, calls, monkeypatch):
    alice, bob, _ = clients
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    assert SEARCH in app.openapi()["paths"]
    assert search(alice, "空") == {"total_notes": 0, "results": []}
    a = add(alice, "分支管理", "版本控制 GitFlow 基础")
    b = add(alice, "系统设计", "单体架构与分布式系统")
    hidden = add(bob, "另一账号", "敏感内容 分布式系统 GitFlow")
    catalog = alice.get(CATALOG, headers=ALICE).json()
    assert catalog == [{"id": b["id"], "title": b["title"]}, {"id": a["id"], "title": a["title"]}]
    for term in ("分支", "gitflow", 'GitFlow" OR NOT * :', "版"):
        found = search(alice, term)
        assert found["total_notes"] == 2
        assert [hit["note_id"] for hit in found["results"]] == [a["id"]]
    found = search(alice, "分布式")
    assert found["results"][0]["text"] == b["content"] and "敏感内容" not in str(found)
    empty = search(alice, "版本控制", note_ids=[b["id"]])
    assert empty["total_notes"] == 1 and empty["results"] == []
    assert empty["mode"] == "keyword" and "关键词" in empty["message"]
    assert search(bob, "分布式", BOB)["results"][0]["note_id"] == hidden["id"]
    assert alice.get(STATUS).json()["calls"] == 0 and not calls


def test_folder_descendants_and_explicit_selection_never_include_other_notes(clients, calls):
    alice, bob, _ = clients
    a = add(alice, "第一章", "持续交付")
    b = add(alice, "第二章", "持续集成")
    c = add(alice, "私人日记", "持续努力")
    parent = alice.post("/api/organization/folders", headers=ALICE, json={"name": "课程"}).json()["id"]
    child = alice.post("/api/organization/folders", headers=ALICE, json={"name": "第二节", "parent_id": parent}).json()["id"]
    with closing(connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (a["id"],)).fetchone()[0]
        organization.assign_folder(db, owner, a["id"], parent)
        organization.assign_folder(db, owner, b["id"], child)
    assert search(alice, "持续", folder_id=parent)["total_notes"] == 2
    assert search(alice, "持续", folder_id=child)["total_notes"] == 1
    for scope in ({"folder_id": parent}, {"note_ids": [b["id"], a["id"]]}):
        payload = {"question": "持续", **scope}
        assert bob.post(SEARCH, headers=BOB, json=payload).status_code == 404
        assert bob.post(ASK, headers=BOB, json=payload).status_code == 404
        turn = ask(alice, "持续", **scope)[-1]
        assert {ref["title"] for ref in turn["turn"]["citations"]} == {"第一章", "第二章"}
        context = str(calls[-1]["context"])
        for datum in (KEY, "alice@example.com", owner, a["id"], b["id"], c["title"], c["content"]):
            assert datum not in context
    with closing(connect()) as db, db:
        db.execute("UPDATE library_items SET folder_id=NULL WHERE note_id=?", (a["id"],))
    original = alice.get(SESSIONS, headers=ALICE).json()[-1]
    followup = {"question": "继续", "folder_id": parent, "session_id": original["id"]}
    assert alice.post(ASK, headers=ALICE, json=followup).status_code == 409
    assert len(calls) == 2


def test_citations_history_scope_and_quota(clients, calls):
    alice, bob, guest = clients
    a = add(alice, "来源甲", "小步提交降低回滚成本")
    b = add(alice, "来源乙", "版本控制规范")
    ids = [a["id"], b["id"]]
    first, _, done = ask(alice, "梳理观点", note_ids=ids)
    assert first == {"type": "delta", "text": "结论 [1]"} and done["type"] == "done"
    session, turn = done["session"], done["turn"]
    assert session["note_ids"] == ids and session["folder_id"] is None
    assert turn["answer"] == "结论 [1] 与案例 [2] [1]"
    assert {ref["note_id"] for ref in turn["citations"]} == set(ids)
    assert turn["model"] == "qa-test-model"
    assert alice.get(SESSIONS, headers=ALICE).json() == [session]
    sid = session["id"]
    path = SESSIONS + "/" + sid
    assert alice.get(path, headers=ALICE).json() == [turn]
    assert bob.get(SESSIONS, headers=BOB).json() == []
    for client, headers, expected in ((bob, BOB, 404), (alice, BOB, 409), (guest, ALICE, 401)):
        assert client.get(path, headers=headers).status_code == expected
        assert client.delete(path, headers=headers).status_code == expected
        assert client.post(ASK, headers=headers, json={"question": "追问", "session_id": sid}).status_code == expected
    assert alice.post(ASK, headers=ALICE, json={"question": "改变范围", "session_id": sid}).status_code == 409
    follow = ask(alice, "再具体说一下", session_id=sid, note_ids=ids)[-1]
    assert follow["session"]["id"] == sid and follow["session"]["title"] == "梳理观点"
    assert calls[-1]["context"]["history"][0]["question"] == "梳理观点"
    assert "[1]" not in calls[-1]["context"]["history"][0]["answer"]
    assert len(alice.get(path, headers=ALICE).json()) == 2
    assert alice.get(STATUS).json()["calls"] == 2 and alice.get(STATUS).json()["total_tokens"] == 28
    assert bob.get(STATUS).json()["calls"] == 0
    assert alice.delete(path, headers=ALICE).status_code == 204
    assert alice.get(path, headers=ALICE).status_code == 404
    assert len(alice.get(CATALOG, headers=ALICE).json()) == 2
    assert not note_chat._active


def test_transcript_revisions_reindex_and_do_not_leak_to_later_turns(clients, calls):
    alice = clients[0]
    url = "https://www.bilibili.com/video/BV1xx411c7mD/"
    note = add(alice, "课堂", "视频来源：<" + url + ">\n\n正文一")
    note_id = note["id"]
    assert search(alice, "BV1xx411c7mD")["results"] == []
    with closing(connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (note_id,)).fetchone()[0]
        note_sources.save(db, owner, note_id, bilibili.Video("课程", url, 84),
                          "[00:00:00] 开始\n[00:01:03] 占位词", "asr", "course")
    first = search(alice, "占位词")["results"]
    assert first == [{"id": 1, "note_id": note_id, "title": "课堂", "kind": "transcript",
                      "text": "占位词", "seconds": 63, "match": "keyword"}]
    done = ask(alice, "占位词")[-1]
    assert done["turn"]["citations"] == first
    old = done["session"]["id"]
    source = "/api/notes/" + note_id + "/source"
    updated = {"index": 1, "expected_version": 0, "text": "杏仁抹茶"}
    assert alice.patch(source, headers=ALICE, json=updated).status_code == 200
    assert search(alice, "占位词")["results"] == []
    assert search(alice, "杏仁")["results"][0]["seconds"] == 63
    follow = {"question": "再说说", "session_id": old}
    assert alice.post(ASK, headers=ALICE, json=follow).status_code == 409
    replacement = {"title": "全新课程", "content": "微积分", "expected_updated_at": note["updated_at"]}
    saved = alice.put("/api/notes/" + note_id, headers=ALICE, json=replacement).json()
    assert search(alice, "正文一")["results"] == []
    assert search(alice, "微积分")["results"][0]["title"] == "全新课程"
    ask(alice, "微积分")
    assert "占位词" not in str(calls[-1]) and url not in str(calls[-1])
    assert len(calls) == 2
    delete(alice, saved)
    assert alice.get(SESSIONS, headers=ALICE).json() == []
    with closing(connect()) as db:
        for table in ("knowledge_sessions", "knowledge_turns", "knowledge_dependencies", "knowledge_docs", "knowledge_fts"):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone()


def test_disjoint_sessions_survive_unrelated_deletions_and_narrow_queries_send_only_matches(clients, calls):
    alice = clients[0]
    a = add(alice, "代码笔记", "分支合并")
    b = add(alice, "健康记录", "注意休息")
    first = ask(alice, "总结分支")[-1]
    assert "健康记录" not in str(calls[-1])
    second = ask(alice, note_ids=[b["id"]])[-1]
    assert first["session"]["id"] != second["session"]["id"]
    delete(alice, a)
    assert alice.get(SESSIONS, headers=ALICE).json() == [second["session"]]
    assert search(alice, "休息")["results"][0]["note_id"] == b["id"]


def test_scope_and_quota_guards_precede_model_calls(clients, calls):
    alice = clients[0]
    request = {"question": "检索"}
    assert alice.post(ASK, headers=ALICE, json=request).status_code == 422
    note = add(alice, "主干开发", "检索")
    add(alice, "其他主题", "文档")
    for payload in (
        {"question": " "}, {"question": "文" * 2001}, {"folder_id": "folder", "note_ids": [note["id"]]},
        {"note_ids": ["a", "a"]}, {"note_ids": []}, {"note_ids": [str(i) for i in range(101)]}, {"extra": "secret"},
    ):
        reply = alice.post(ASK, headers=ALICE, json={**request, **payload})
        assert reply.status_code == 422 and "secret" not in reply.text
    assert alice.post(ASK, headers=ALICE, json={"question": "极地探险"}).status_code == 422
    assert alice.post(SEARCH, json=request).status_code == 422
    assert alice.post(ASK, headers={"X-Expected-Account": ALICE["X-Expected-Account"]}, json=request).status_code == 422
    assert alice.post(ASK, headers={**ALICE, "X-Expected-Model-Version": "8"}, json=request).status_code == 409
    assert alice.post(ASK, headers={**ALICE, "Origin": "https://other.test"}, json=request).status_code == 403
    with closing(connect()) as db, db:
        ai_usage.ensure_tables(db)
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (note["id"],)).fetchone()[0]
        ai_usage.set_limit(db, owner, 0)
    assert alice.post(ASK, headers=ALICE, json=request).status_code == 429
    assert len(search(alice, "检索")["results"]) == 1
    assert alice.get(STATUS).json()["calls"] == 0 and not calls


def test_history_and_context_caps(clients, calls, monkeypatch):
    alice = clients[0]
    add(alice, "单元一", "示例正文")
    monkeypatch.setattr(note_chat, "_HISTORY_LIMIT", 3)
    monkeypatch.setattr(note_chat, "_CONTEXT_TURNS", 2)
    sid = None
    for i in range(5):
        sid = ask(alice, f"示例 {i}", session_id=sid)[-1]["session"]["id"]
    assert [q["question"] for q in calls[-1]["context"]["history"]] == ["示例 2", "示例 3"]
    assert [q["question"] for q in alice.get(SESSIONS + "/" + sid, headers=ALICE).json()] == ["示例 2", "示例 3", "示例 4"]


def test_changed_note_between_retrieval_and_charge_is_free(clients, calls, monkeypatch):
    alice = clients[0]
    a = add(alice, "重点", "正文")
    prepare = knowledge._answer_context

    def changed(*args):
        snapshot = prepare(*args)
        delete(alice, a)
        return snapshot

    monkeypatch.setattr(knowledge, "_answer_context", changed)
    response = alice.post(ASK, headers=ALICE, json={"question": "概括"})
    assert response.status_code == 409
    assert alice.get(STATUS).json()["calls"] == 0
    assert not calls and not note_chat._active


def test_interrupted_stream_and_deleted_source_cannot_create_sessions(clients, monkeypatch):
    alice = clients[0]
    a = add(alice, "文献", "要点")

    async def interrupted(**kwargs):
        yield {"type": "delta", "text": "部分"}

    monkeypatch.setattr(bailian, "stream_chat", interrupted)
    assert ask(alice)[-1]["type"] == "error"

    async def removed(**kwargs):
        yield {"type": "delta", "text": "回答 [1]"}
        with closing(connect()) as db, db:
            db.execute("DELETE FROM notes WHERE id=?", (a["id"],))
        yield {"type": "done", "usage": None}

    monkeypatch.setattr(bailian, "stream_chat", removed)
    assert ask(alice)[-1]["type"] == "error"
    assert not note_chat._active
    assert alice.get(SESSIONS, headers=ALICE).json() == []
    assert alice.get(STATUS).json()["calls"] == 2


def test_long_note_overview_samples_ending_and_followups_retain_original_question(clients, calls):
    alice = clients[0]
    a = add(alice, "笔记甲", "开头片段" + "文" * 18000 + "末尾片段")
    b = add(alice, "笔记乙", "第二篇")
    assert search(alice, "梳理核心")["results"] == []
    done = ask(alice, "梳理核心")[-1]
    excerpts = calls[-1]["context"]["passages"]
    assert 2 <= len(excerpts) <= 24
    assert "末尾片段" in str(excerpts) and "开头片段" in str(excerpts) and "第二篇" in str(excerpts)
    sid = done["session"]["id"]
    ask(alice, "继续", session_id=sid)
    ask(alice, "再具体说说", session_id=sid)
    assert {p["title"] for p in calls[-1]["context"]["passages"]} == {a["title"], b["title"]}


def test_new_revisions_block_stale_sessions_but_retain_user_visible_history(clients):
    alice = clients[0]
    note = add(alice, "代码", "React")
    session = ask(alice, "React")[-1]["session"]
    path = SESSIONS + "/" + session["id"]
    with closing(connect()) as db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (note["id"],)).fetchone()[0]
    key = (owner, "knowledge:" + session["id"])
    note_chat._reserve(key)
    try:
        assert alice.delete(path, headers=ALICE).status_code == 409
        query = {"session_id": session["id"], "question": "React"}
        assert alice.post(ASK, headers=ALICE, json=query).status_code == 409
    finally:
        note_chat._release(key)
    edit = {"title": "代码", "content": "Vue", "expected_updated_at": note["updated_at"]}
    assert alice.put("/api/notes/" + note["id"], headers=ALICE, json=edit).status_code == 200
    assert alice.post(ASK, headers=ALICE, json=query).status_code == 409
    assert len(alice.get(path, headers=ALICE).json()) == 1
    assert alice.get(STATUS).json()["calls"] == 1
