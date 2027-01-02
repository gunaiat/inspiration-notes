"""Account-scoped note relationships, using isolated local sessions and real FTS passages."""

from contextlib import closing

import pytest

from app import bilibili, knowledge_vectors, note_sources
from app.database import connect

ROOT = "/api/knowledge/relations/"
ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    # Exercise the model-unavailable path even when the developer has installed the weights.
    monkeypatch.setattr(knowledge_vectors, "schedule", lambda owner: None)
    monkeypatch.setattr(knowledge_vectors, "ready_vectors", lambda db, owner, ids: {})


def add(client, title, text):
    result = client.post("/api/notes", json={"title": title, "content": text})
    assert result.status_code == 201
    return result.json()


def read(client, note, headers=ALICE):
    result = client.get(ROOT + note["id"], headers=headers)
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    return result.json()


def pair(a, b):
    return ROOT + a["id"] + "/" + b["id"]


def delete(client, note):
    response = client.delete("/api/notes/" + note["id"], params={"expected_updated_at": note["updated_at"]})
    assert response.status_code == 204


def test_evidence_excludes_duplicates_noise_and_ignored_suggestions(clients):
    alice, bob, _ = clients
    a = add(alice, "主干策略", "Git 公共分支禁止改写历史。")
    add(alice, "复制的笔记", " git   公共分支禁止改写历史。 ")
    b = add(alice, "回滚提交", "使用 git revert 撤销公共分支的错误提交。")
    duplicate = add(alice, "回滚示范", b["content"])
    add(alice, "无关内容", "公共交通线路查询。")
    add(bob, "他人的笔记", "Git 公共分支的私有规则。")
    found, = read(alice, a)["suggestions"]
    assert found["id"] in {b["id"], duplicate["id"]}
    assert found["source"]["text"] == a["content"] and found["target"]["text"] == b["content"]
    assert found["source"]["match"] == found["target"]["match"] == "keyword"
    assert "公共分支" in found["topics"] and "Git" in found["reason"]
    assert alice.put(pair(a, found) + "/ignore", headers=ALICE).status_code == 204
    assert read(alice, a) == {"links": [], "suggestions": [], "indexing": False}
    assert a["id"] not in {item["id"] for item in read(alice, found)["suggestions"]}
    assert alice.put(pair(found, a), headers=ALICE).status_code == 204
    assert read(alice, a) == {"links": [found], "suggestions": [], "indexing": False}
    assert alice.put(pair(a, found) + "/ignore", headers=ALICE).status_code == 409
    assert alice.get("/api/ai/status").json()["calls"] == 0
    delete(alice, b if b["id"] == found["id"] else duplicate)
    assert not read(alice, a)["links"]


def test_manual_links_are_symmetric_idempotent_and_follow_renames(clients):
    alice, _, _ = clients
    a = add(alice, "笔记甲", "厨房备菜表")
    b = add(alice, "笔记乙", "")
    assert read(alice, a) == {"links": [], "suggestions": [], "indexing": False}
    for left, right in ((a, b), (b, a)):
        assert alice.put(pair(left, right), headers=ALICE).status_code == 204
    link, = read(alice, a)["links"]
    assert link == {"id": b["id"], "title": b["title"], "reason": "手动关联",
                    "topics": [], "source": None, "target": None}
    b = alice.put("/api/notes/" + b["id"], json={
        "expected_updated_at": b["updated_at"], "title": "菜谱", "content": "热菜的备菜表写在左边。",
    }).json()
    forward, = read(alice, a)["links"]
    reverse, = read(alice, b)["links"]
    assert forward["title"] == "菜谱" and reverse["title"] == a["title"]
    assert forward["target"]["text"] == reverse["source"]["text"] == b["content"]
    assert "备菜表" in reverse["topics"]
    assert alice.delete(pair(b, a), headers=ALICE).status_code == 204
    for note in (a, b):
        assert read(alice, note)["links"] == []
        assert alice.get("/api/notes/" + note["id"]).json()["content"] == note["content"]


def test_current_caption_correction_replaces_evidence_and_deletion_removes_both_states(clients):
    alice, _, _ = clients
    a = add(alice, "故障演练", "数据库事务失败后执行 ROLLBACK")
    b = add(alice, "视频", "第一节")
    c = add(alice, "事例", "数据库事务恢复 ROLLBACK")
    with closing(connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (a["id"],)).fetchone()[0]
        video = bilibili.Video("课程", "https://www.bilibili.com/video/BV1xx411c7mD/", 84)
        note_sources.save(db, owner, b["id"], video, "[00:00:01] 开始\n[00:01:03] 数据库事务使用 ROLLBACK",
                          "captions", "course")
    assert alice.put(pair(a, c) + "/ignore", headers=ALICE).status_code == 204
    suggestion, = read(alice, a)["suggestions"]
    assert suggestion["id"] == b["id"] and suggestion["target"]["kind"] == "transcript"
    assert suggestion["target"]["seconds"] == 63
    assert alice.put(pair(a, b), headers=ALICE).status_code == 204
    assert read(alice, b)["links"][0]["source"]["seconds"] == 63
    change = {"index": 1, "text": "森林与河流", "expected_version": 0}
    assert alice.patch("/api/notes/" + b["id"] + "/source", headers=ALICE, json=change).status_code == 200
    link, = read(alice, a)["links"]
    assert link["source"] is None and link["target"] is None and link["topics"] == []
    delete(alice, a)
    assert read(alice, b) == {"links": [], "suggestions": [], "indexing": False}
    with closing(connect()) as db:
        assert not db.execute("SELECT 1 FROM knowledge_links").fetchall()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_unauthorized_read_and_pair_changes_are_blocked_for_both_endpoints(clients):
    alice, bob, guest = clients
    a = add(alice, "Alice", "金蝶软件部署")
    b = add(bob, "Bob", "金蝶软件升级")
    assert alice.get(ROOT + a["id"]).status_code == 422
    assert alice.get(ROOT + a["id"], headers={**ALICE, "Origin": "https://other.test"}).status_code == 403
    assert alice.put(pair(a, a), headers=ALICE).status_code == 422
    for client, headers, status in ((bob, BOB, 404), (alice, BOB, 409), (guest, ALICE, 401)):
        assert client.get(ROOT + a["id"], headers=headers).status_code == status
        assert client.put(pair(a, b), headers=headers).status_code == status
        assert client.put(pair(b, a) + "/ignore", headers=headers).status_code == status
        assert client.delete(pair(b, a), headers=headers).status_code == status
    assert alice.put(pair(a, b), headers=ALICE).status_code == 404
    assert read(alice, a) == read(bob, b, BOB) == {"links": [], "suggestions": [], "indexing": False}

    c = add(alice, "私有", "园艺")
    assert alice.put(pair(a, c), headers=ALICE).status_code == 204
    with closing(connect()) as db, db:
        db.execute("UPDATE notes SET owner_id=(SELECT owner_id FROM notes WHERE id=?) WHERE id=?", (b["id"], c["id"]))
        assert not db.execute("SELECT 1 FROM knowledge_links").fetchall()
    assert read(alice, a)["links"] == read(bob, c, BOB)["links"] == []


def test_semantic_matches_use_only_owned_passages_and_require_support(clients, monkeypatch):
    alice, bob, _ = clients
    a = add(alice, "提问", "如何找回误删的文件")
    b = add(alice, "答案", "从回收站还原资料")
    c = add(alice, "其他", "森林里的动植物")
    add(bob, "私人资料", b["content"])
    assert read(alice, a)["suggestions"] == []
    encoded = {a["id"]: (1., 0.), b["id"]: (.96, .28), c["id"]: (.6, .8)}

    def vectors(db, owner, ids):
        assert set(ids) <= encoded.keys()
        return {db.execute("SELECT first_id FROM knowledge_docs WHERE note_id=?", (key,)).fetchone()[0]: encoded[key]
                for key in ids}

    monkeypatch.setattr(knowledge_vectors, "ready_vectors", vectors)
    match, = read(alice, a)["suggestions"]
    assert match["id"] == b["id"] and "语义" in match["reason"]
    assert match["source"]["match"] == match["target"]["match"] == "semantic"
    assert match["source"]["text"] == a["content"] and match["target"]["text"] == b["content"]
    delete(alice, b)
    assert read(alice, a) == {"links": [], "suggestions": [], "indexing": False}


def test_shared_templates_and_generic_actions_do_not_force_a_recommendation(clients):
    alice, _, _ = clients
    a = add(alice, "课程笔记", "## 核心概念\n把修复分支合入公共分支前先检查自动测试结果。")
    add(alice, "课程笔记", "## 核心概念\n先检查公开字幕与视频时长是否对应。")
    add(alice, "课程笔记", "## 核心概念\n")
    assert read(alice, a) == {"links": [], "suggestions": [], "indexing": False}
