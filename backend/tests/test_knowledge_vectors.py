"""Exercise real SQLite bindings and scoped API retrieval without model downloads."""

from contextlib import closing
import json
import struct
from threading import Event
from time import monotonic, sleep

import pytest

from app import bailian, bilibili, knowledge_index, knowledge_vectors, local_embeddings, note_sources, organization
from app.database import connect

INDEX = "/api/knowledge/index"
SEARCH = "/api/knowledge/search"
ASK = "/api/knowledge/ask"
ALICE = {"X-Expected-Account": "alice@example.com", "X-Expected-Model-Version": "0"}
BOB = {**ALICE, "X-Expected-Account": "bob@example.com"}


class Encoder:
    """Two orthogonal semantic groups. No shared substrings are needed for a hit."""

    def __init__(self):
        self.indexed = []
        self.fail = False
        self.gate = None

    def encode(self, text, *, query=False):
        if not query:
            self.indexed.append(text)
            if self.gate:
                assert self.gate.wait(timeout=10)
        if self.fail and (query or "校对" in text):
            raise RuntimeError("private provider details")
        related = "撤销" in text or "revert" in text
        return struct.pack("<512f", float(related), float(not related), *([0] * 510))


@pytest.fixture
def encoder(monkeypatch):
    fake = Encoder()
    monkeypatch.setattr(local_embeddings, "encoder", lambda **kwargs: fake)
    monkeypatch.setattr(local_embeddings, "model_status", lambda **kwargs: "ready")
    return fake


def add(client, title, content):
    response = client.post("/api/notes", json={"title": title, "content": content})
    assert response.status_code == 201
    return response.json()


def attach(note, transcript):
    url = "https://www.bilibili.com/video/BV1xx411c7mD/"
    with closing(connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (note["id"],)).fetchone()[0]
        note_sources.save(db, owner, note["id"], bilibili.Video("课堂", url, 60), transcript, "asr", "course")
    return owner


def settled(client, headers=ALICE):
    deadline = monotonic() + 10
    while True:
        r = client.get(INDEX, headers=headers)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        if r.json()["status"] != "indexing":
            return r.json()
        assert monotonic() < deadline
        sleep(.01)


def test_reuse_only_current_passages_on_edit_correction_and_delete(clients, encoder):
    alice, bob, guest = clients
    assert settled(alice)["status"] == "empty"
    note = add(alice, "版本", "保留历史")
    owner = attach(note, "[00:00:04] git revert\n[00:00:16] 相同片段\n[00:00:18] 相同片段")
    path = "/api/notes/" + note["id"]
    assert settled(alice)["ready"] == 4
    assert settled(bob, BOB)["total"] == 0
    assert guest.get(INDEX, headers=ALICE).status_code == 401
    assert alice.post(INDEX + "/retry", headers=BOB).status_code == 409
    assert sorted(encoder.indexed) == sorted(["版本 保留历史", "git revert", "相同片段"])
    encoder.indexed.clear()
    r = alice.patch(path + "/source", headers=ALICE, json={"index": 0, "expected_version": 0, "text": "新的字幕"})
    assert r.status_code == 200
    with closing(connect()) as db:
        assert not knowledge_vectors.ready_vectors(db, owner, [note["id"]])
        assert not db.execute("SELECT 1 FROM knowledge_fts").fetchone()
    assert settled(alice)["ready"] == 4
    assert encoder.indexed == ["新的字幕"]
    assert alice.post(SEARCH, headers=ALICE, json={"question": "revert"}).json()["results"] == []
    edited = alice.put(path, json={"title": "版本", "content": "正文更新", "expected_updated_at": note["updated_at"]})
    assert settled(alice)["ready"] == 4
    assert encoder.indexed == ["新的字幕", "版本 正文更新"]
    assert alice.delete(path, params={"expected_updated_at": edited.json()["updated_at"]}).status_code == 204
    with closing(connect()) as db:
        for table in ("knowledge_parts", "knowledge_vectors", "knowledge_fts"):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_in_flight_work_cannot_resurrect_a_deleted_or_replaced_row(clients, encoder):
    alice = clients[0]
    old = add(alice, "临时", "git revert")
    encoder.gate = Event()
    try:
        assert alice.get(INDEX, headers=ALICE).json()["status"] == "indexing"
        pending = alice.post(SEARCH, headers=ALICE, json={"question": "revert"}).json()
        assert pending["mode"] == "keyword" and pending["message"] and pending["results"]
        deadline = monotonic() + 5
        while not encoder.indexed:
            assert monotonic() < deadline
            sleep(.01)
        assert alice.delete("/api/notes/" + old["id"], params={"expected_updated_at": old["updated_at"]}).is_success
        add(alice, "新文档", "花卉")
        assert alice.get(INDEX, headers=ALICE).json()["ready"] == 0
    finally:
        encoder.gate.set()
    assert settled(alice)["ready"] == 1
    assert alice.post(SEARCH, headers=ALICE, json={"question": "撤销"}).json()["results"] == []
    assert encoder.indexed == ["临时 git revert", "新文档 花卉"]


def test_retry_only_failed_passages_and_model_unavailable_fallback(clients, encoder):
    alice, bob, _ = clients
    a = add(alice, "修订", "校对字幕")
    add(alice, "其他", "字典")
    add(bob, "私有", "校对")
    encoder.fail = True
    result = settled(alice)
    assert result["status"] == "failed" and result["failed"] == result["ready"] == 1
    assert settled(bob, BOB)["failed"] == 1
    payload = {"question": "校对"}
    hit = alice.post(SEARCH, headers=ALICE, json=payload).json()
    assert hit["mode"] == "keyword" and hit["results"][0]["note_id"] == a["id"]
    assert "private" not in str(hit)
    encoder.fail = False
    encoder.indexed.clear()
    assert alice.post(INDEX + "/retry", headers=ALICE).status_code == 200
    assert settled(alice)["ready"] == 2 and encoder.indexed == ["修订 校对字幕"]
    assert settled(bob, BOB)["failed"] == 1
    encoder.fail = True
    result = alice.post(SEARCH, headers=ALICE, json=payload).json()
    assert result["mode"] == "keyword" and result["results"] and "private" not in str(result)


def test_m0_fts_migration_and_missing_model_leave_keyword_search_available(clients):
    alice = clients[0]
    a = add(alice, "课程", "兼容旧数据")
    with closing(connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (a["id"],)).fetchone()[0]
        knowledge_index.ensure(db)
        knowledge_index._index(db, owner, a["id"])
        assert not db.execute("SELECT * FROM knowledge_parts").fetchall()
    status = settled(alice)
    assert status["status"] == "unavailable" and status["model_status"] == "disabled"
    assert alice.post(INDEX + "/retry", headers=ALICE).json()["total"] == 1
    r = alice.post(SEARCH, headers=ALICE, json={"question": "旧数据"}).json()
    assert r["mode"] == "keyword" and r["message"] and r["results"][0]["text"] == "兼容旧数据"


def test_model_status_separates_empty_index_missing_files_and_failed_verification(clients, tmp_path, monkeypatch):
    alice = clients[0]
    monkeypatch.setenv("INSPIRATION_KNOWLEDGE_MODEL", local_embeddings.NAME)
    monkeypatch.setenv("INSPIRATION_KNOWLEDGE_MODEL_DIR", str(tmp_path))
    empty = settled(alice)
    assert empty["status"] == "empty" and empty["model_status"] == "missing"
    add(alice, "测试", "部署检查")
    missing = settled(alice)
    assert missing["model_status"] == "missing" and "未安装" in missing["message"]
    (tmp_path / "model_quantized.onnx").write_bytes(b"truncated")
    (tmp_path / "tokenizer.json").write_bytes(b"invalid")
    status = alice.post(INDEX + "/retry", headers=ALICE).json()
    assert status["status"] == "unavailable" and status["model_status"] == "corrupt"
    assert "损坏" in status["message"] and str(tmp_path) not in str(status)
    result = alice.post(SEARCH, headers=ALICE, json={"question": "部署检查"}).json()
    assert result["mode"] == "keyword" and result["message"] == status["message"] and result["results"]


def test_semantic_limit_counts_selected_passages_and_keeps_all_keyword_evidence(clients, encoder, monkeypatch):
    alice, bob, _ = clients
    monkeypatch.setattr(knowledge_vectors, "SEMANTIC_LIMIT", 2)
    a = add(alice, "版本", "历史")
    attach(a, "[00:00:05] git revert")
    add(bob, "范围外", "撤销")
    assert settled(bob, BOB)["ready"] == 1
    info = settled(alice)
    assert info["semantic_limit"] == info["ready"] == 2 and info["model_status"] == "ready"
    payload = {"question": "撤销"}
    assert alice.post(SEARCH, headers=ALICE, json=payload).json()["mode"] == "hybrid"
    last = add(alice, "第三段", "撤销操作")
    assert settled(alice)["ready"] == 3
    scoped = alice.post(SEARCH, headers=ALICE, json={**payload, "note_ids": [a["id"]]}).json()
    assert scoped["mode"] == "hybrid" and scoped["results"][0]["match"] == "semantic"

    def unexpected(*args, **kwargs):
        pytest.fail("An oversized scope must skip query encoding and vector scanning")

    async def answer(**kwargs):
        yield {"type": "delta", "text": "操作 [1]"}
        yield {"type": "done", "usage": None}

    monkeypatch.setattr(encoder, "encode", unexpected)
    monkeypatch.setattr(knowledge_vectors, "_scan", unexpected)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "offline-only")
    monkeypatch.setattr(bailian, "stream_chat", answer)
    result = alice.post(SEARCH, headers=ALICE, json=payload).json()
    assert result["mode"] == "keyword" and "超过 2 个片段" in result["message"]
    assert [row["note_id"] for row in result["results"]] == [last["id"]]
    response = alice.post(ASK, headers=ALICE, json=payload)
    turn = json.loads(response.text.splitlines()[-1])["turn"]
    assert turn["mode"] == "keyword" and turn["message"] == result["message"]
    assert turn["citations"][0]["note_id"] == last["id"]


def test_invalid_embedding_can_be_repaired_without_recomputing_healthy_rows(clients, encoder):
    alice = clients[0]
    note = add(alice, "课程", "原始记录")
    add(alice, "不变", "其他材料")
    assert settled(alice)["ready"] == 2
    encoder.indexed.clear()
    with closing(connect()) as db, db:
        db.execute("UPDATE knowledge_vectors SET embedding=x'00' WHERE note_id=?", (note["id"],))
    assert settled(alice)["failed"] == 1
    hit = alice.post(SEARCH, headers=ALICE, json={"question": "原始记录"}).json()
    assert hit["mode"] == "keyword" and hit["results"][0]["note_id"] == note["id"]
    assert alice.post(INDEX + "/retry", headers=ALICE).is_success
    assert settled(alice)["ready"] == 2 and encoder.indexed == ["课程 原始记录"]


def test_hybrid_search_and_chat_respect_scope_and_cite_original_caption(clients, encoder, monkeypatch):
    alice, bob, _ = clients
    a = add(alice, "公共仓库", "课堂大纲")
    owner = attach(a, "[00:00:05] git revert\n[00:00:07] git revert")
    b = add(alice, "另一个文件夹", "git revert 范围外")
    hidden = add(bob, "其他账号", "git revert 秘密")
    folder = alice.post("/api/organization/folders", headers=ALICE, json={"name": "收藏"}).json()["id"]
    with closing(connect()) as db, db:
        organization.assign_folder(db, owner, a["id"], folder)
    assert settled(alice)["ready"] == 4 and settled(bob, BOB)["ready"] == 1
    with closing(connect()) as db:
        assert not knowledge_vectors.ready_vectors(db, owner, [hidden["id"]])
    calls = []

    async def answer(**kwargs):
        calls.append(kwargs["context"]["passages"])
        yield {"type": "delta", "text": "回退操作 [1]"}
        yield {"type": "done", "usage": None}

    monkeypatch.setenv("DASHSCOPE_API_KEY", "offline-only")
    monkeypatch.setattr(bailian, "stream_chat", answer)
    for scope in ({"folder_id": folder}, {"note_ids": [a["id"]]}):
        payload = {"question": "撤销", **scope}
        result = alice.post(SEARCH, headers=ALICE, json=payload).json()
        assert result["mode"] == "hybrid" and result["total_notes"] == 1
        hit, = result["results"]
        assert hit["match"] == "semantic" and hit["seconds"] == 5 and hit["note_id"] == a["id"]
        exact = alice.post(SEARCH, headers=ALICE, json={**payload, "question": "revert"}).json()
        assert [match["match"] for match in exact["results"]] == ["hybrid"]
        response = alice.post(ASK, headers=ALICE, json=payload)
        turn = json.loads(response.text.splitlines()[-1])["turn"]
        assert turn["mode"] == "hybrid" and hit in turn["citations"]
        assert calls[-1][0]["text"] == hit["text"]
        assert "秘密" not in str(calls) and b["title"] not in str(calls) and "embedding" not in str(calls)
        for endpoint in (SEARCH, ASK):
            assert bob.post(endpoint, headers=BOB, json=payload).status_code == 404
    assert len(calls) == 2


def test_bm25_statistics_are_private_to_the_account_and_selection(clients):
    alice, bob, _ = clients
    a = add(alice, "A", "kafka")
    # The tie breaker is FTS rowid. Index A first so the check reliably catches
    # a flip caused by the extra "kafka" documents, regardless of note order.
    assert settled(alice)["total"] == 1
    b = add(alice, "B", "redis")

    def titles(**scope):
        r = alice.post(SEARCH, headers=ALICE, json={"question": "kafka redis", **scope})
        return [item["title"] for item in r.json()["results"]]

    assert titles() == ["A", "B"]
    for _ in range(12):
        add(bob, "额外材料", "kafka")
    assert settled(bob, BOB)["total"] == 12
    assert titles() == ["A", "B"]
    add(alice, "不在所选范围", "kafka")
    assert settled(alice)["total"] == 3
    assert titles(note_ids=[a["id"], b["id"]]) == ["A", "B"]


def test_repeat_captions_cannot_crowd_out_other_results(clients, encoder):
    alice = clients[0]
    a = add(alice, "Kafka", "Kafka")
    attach(a, "\n".join(f"[00:00:{i:02d}] kafka" for i in range(30)))
    for i in range(6):
        add(alice, f"实践 {i}", f"Kafka 消息队列使用案例 {i}")
    assert settled(alice)["ready"] == 37
    hits = alice.post(SEARCH, headers=ALICE, json={"question": "kafka"}).json()["results"]
    assert len({p["note_id"] for p in hits}) == 7
    assert len([p for p in hits if p["kind"] == "transcript"]) == 1


def test_vector_version_change_reencodes_without_rebuilding_fts(clients, encoder, monkeypatch):
    alice = clients[0]
    add(alice, "课程", "旧版本")
    assert settled(alice)["ready"] == 1
    with closing(connect()) as db, db:
        db.execute("CREATE TRIGGER keep_fts BEFORE DELETE ON knowledge_docs BEGIN SELECT RAISE(ABORT,'FTS'); END")
    monkeypatch.setattr(local_embeddings, "INDEX_VERSION", "next")
    assert settled(alice)["ready"] == 1
    assert encoder.indexed == ["课程 旧版本"] * 2
    with closing(connect()) as db:
        assert db.execute("SELECT count(*) FROM knowledge_vectors").fetchone()[0] == 1


def test_windows_cover_every_token_for_long_headings_and_queries():
    for length in (2, 10, 512, 513, 700, 958, 959, 2002):
        spans = list(local_embeddings._windows(length))
        assert all(end - start + 2 <= 512 for start, end in spans)
        assert {i for start, end in spans for i in range(start, end)} == set(range(1, length - 1))
