"""Annotations refer to rendered selections and must never change the original Markdown."""

from contextlib import closing

from app import annotations
from app.database import connect

API = "/api/annotations"
ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}
STYLE = {"kind": "highlight", "color": "green", "comment": "  关于 100% 的解释  ", "favorite": True}


def selection(client):
    note = client.post("/api/notes", headers=ALICE, json={"title": "Git 实操", "content": "先**提交**，再合并。"}).json()
    return note, {
        **STYLE, "note_id": note["id"], "note_updated_at": note["updated_at"], "position": 1,
        "prefix": "先", "quote": "提交", "suffix": "，再合并。", "unique_quote": True,
    }


def test_annotation_lifecycle_revision_and_note_cascade(clients):
    alice = clients[0]
    note, data = selection(alice)
    url = "/api/notes/" + note["id"]
    response = alice.post(API, headers=ALICE, json=data)
    assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
    first = response.json()
    assert first["revision"] == 1 and first["comment"] == STYLE["comment"].strip()
    assert alice.post(API, headers=ALICE, json=data).status_code == 409
    item = API + "/" + first["id"]
    assert alice.get(API, headers=ALICE, params={"note_id": note["id"]}).json() == [first]
    edit = {**STYLE, "kind": "underline", "color": "blue", "revision": 1, "favorite": False}
    updated = alice.put(item, headers=ALICE, json=edit).json()
    assert updated["revision"] == 2 and not updated["favorite"] and updated["kind"] == "underline"
    assert updated["updated_at"] > first["updated_at"] and updated["position"] == 1
    assert alice.put(item, headers=ALICE, json=edit).status_code == 409
    assert alice.delete(item, headers=ALICE, params={"revision": 1}).status_code == 409
    assert alice.get(url, headers=ALICE).json() == note
    new_note = alice.put(url, headers=ALICE, json={
        "title": "更新标题", "content": "笔记已修改", "expected_updated_at": note["updated_at"],
    }).json()
    assert alice.post(API, headers=ALICE, json=data).json()["detail"] == "Note changed"
    result, = alice.post(API + "/search", headers=ALICE, json={}).json()["items"]
    assert result["title"] == "更新标题" and result["quote"] == "提交"
    assert alice.delete(url, headers=ALICE, params={"expected_updated_at": new_note["updated_at"]}).status_code == 204
    with closing(connect()) as db:
        assert db.execute("SELECT count(*) FROM note_annotations").fetchone()[0] == 0


def test_account_isolation_and_local_guard(clients):
    alice, bob, guest = clients
    note, data = selection(alice)
    for client, headers, status in (
        (guest, ALICE, 401), (alice, {}, 422), (bob, ALICE, 409),
        (alice, {**ALICE, "Origin": "https://example.com"}, 403), (bob, BOB, 404),
    ):
        response = client.post(API, headers=headers, json=data)
        assert response.status_code == status and "提交" not in response.text
    created = alice.post(API, headers=ALICE, json=data).json()
    item = API + "/" + created["id"]
    assert bob.get(API, headers=BOB, params={"note_id": note["id"]}).status_code == 404
    assert bob.put(item, headers=BOB, json={**STYLE, "revision": 1}).status_code == 404
    assert bob.delete(item, headers=BOB, params={"revision": 1}).status_code == 404
    assert bob.post(API + "/search", headers=BOB, json={}).json() == {"total": 0, "items": []}
    assert alice.delete(item, headers=ALICE, params={"revision": 1}).status_code == 204
    assert alice.get(API, headers=ALICE, params={"note_id": note["id"]}).json() == []
    assert alice.get("/api/notes/" + note["id"], headers=ALICE).json() == note


def test_literal_search_combined_filters_and_limit(clients, monkeypatch):
    alice = clients[0]
    monkeypatch.setattr(annotations, "_LIMIT", 2)
    _, data = selection(alice)
    first = alice.post(API, headers=ALICE, json=data).json()
    second = alice.post(API, headers=ALICE, json={
        **data, "position": 5, "quote": "合并", "favorite": False, "comment": "", "color": "yellow",
    }).json()
    assert alice.post(API, headers=ALICE, json={**data, "position": 6}).json()["detail"] == "Annotation limit"

    def search(**options):
        return alice.post(API + "/search", headers=ALICE, json=options).json()

    assert search(query="git") == {"total": 2, "items": [second, first]}
    assert search(offset=1) == {"total": 2, "items": [first]}
    assert search(query="%")["items"] == [first]
    assert search(query="合并")["items"] == [second]
    assert search(color="green", filter="commented")["items"] == [first]
    assert search(filter="favorite")["items"] == [first]
    assert not search(color="yellow", filter="favorite")["items"]


def test_bad_payloads_are_rejected_without_echoing_selection(clients):
    alice = clients[0]
    _, data = selection(alice)
    for invalid in [
        {"color": "invalid"}, {"kind": "invalid"}, {"quote": " "}, {"quote": "字" * 4001},
        {"position": -1}, {"position": True}, {"favorite": "true"}, {"prefix": "字" * 49},
        {"comment": "字" * 2001}, {"owner_id": "other"},
    ]:
        response = alice.post(API, headers=ALICE, json={**data, **invalid})
        assert response.status_code == 422 and "提交" not in response.text and "解释" not in response.text
