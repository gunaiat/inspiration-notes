"""Organization metadata must never widen access or invalidate unrelated edits."""

from contextlib import closing
from io import BytesIO
from zipfile import ZipFile

import pytest

from app import bilibili, note_sources, notes, organization


ROOT = "/api/organization"
FOLDERS = ROOT + "/folders"
ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}


def folder(client, name="资料", parent_id=None, user=ALICE):
    result = client.post(FOLDERS, json={"name": name, "parent_id": parent_id}, headers=user)
    assert result.status_code == 201, result.text
    return result.json()


def create(client, title="课程"):
    note = client.post("/api/notes", json={"title": title, "content": "# " + title + "\n秘密"}).json()
    return {"id": note["id"], "expected_updated_at": note["updated_at"], "revision": 0}


def change(client, *selection, user=ALICE, **updates):
    return client.patch(ROOT + "/notes", headers=user, json={"notes": list(selection), **updates})


def test_folder_trees_prevent_cycles_duplicates_and_cross_account_access(clients):
    alice, bob, guest = clients
    assert guest.get(FOLDERS, headers=ALICE).status_code == 401
    assert alice.get(FOLDERS).status_code == 422
    assert alice.get(ROOT, headers=BOB).status_code == 409
    root = folder(alice, "Git")
    nested = folder(alice, "分支", root["id"])
    leaf = folder(alice, "实践", nested["id"])
    assert not bob.get(FOLDERS, headers=BOB).json()
    assert folder(bob, "Git", user=BOB)["id"] != root["id"]
    assert alice.post(FOLDERS, json={"name": " git "}, headers=ALICE).status_code == 409
    assert alice.post(FOLDERS, json={"name": "a/b"}, headers=ALICE).status_code == 422
    assert bob.post(FOLDERS, json={"name": "x", "parent_id": root["id"]}, headers=BOB).status_code == 404
    path = FOLDERS + "/" + root["id"]
    assert bob.delete(path + "?version=0", headers=BOB).status_code == 404
    assert alice.delete(path + "?version=0", headers=ALICE).status_code == 409
    for target in (root, nested, leaf):
        result = alice.put(path, headers=ALICE, json={"version": 0, "name": "Git", "parent_id": target["id"]})
        assert result.status_code == 409
    new_root = folder(alice, "学习")
    edit = {"version": 0, "name": "Git 规范", "parent_id": new_root["id"]}
    assert alice.put(path, headers=ALICE, json=edit).json() == {**edit, "version": 1, "id": root["id"]}
    assert alice.put(path, headers=ALICE, json=edit).status_code == 409


def test_descendants_move_preserve_content_and_handle_deleted_leaf(clients):
    alice, bob, _ = clients
    root = folder(alice)
    nested = folder(alice, "下篇", root["id"])
    other = folder(bob, user=BOB)
    n, m = create(alice), create(alice)
    assert change(alice, n, folder_id=other["id"]).status_code == 404
    with closing(notes._connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (n["id"],)).fetchone()[0]
        organization.assign_folder(db, owner, n["id"], nested["id"])
        note_sources.save(db, owner, n["id"], bilibili.Video("原始标题", "https://www.bilibili.com/video/BV1xx411c7mD/", 90),
                          "秘密字幕", "captions", "course", detail="deep", prompt_version=2)
        assert organization.folder_note_ids(db, owner, root["id"]) == [n["id"]]
    assert change(alice, m, folder_id=root["id"]).status_code == 204
    assert alice.delete(FOLDERS + "/" + nested["id"] + "?version=0", headers=ALICE).status_code == 204
    result = alice.get(ROOT, headers=ALICE)
    assert result.headers["cache-control"] == "no-store" and "秘密" not in result.text
    item = next(item for item in result.json()["items"] if item["id"] == n["id"])
    assert item["folder_id"] == root["id"] and item["revision"] == 2
    assert item["detail"] == "deep" and item["prompt_version"] == 2
    assert alice.delete(FOLDERS + "/" + root["id"] + "?version=0", headers=ALICE).status_code == 204
    assert all(item["folder_id"] is None for item in alice.get(ROOT, headers=ALICE).json()["items"])
    assert alice.get("/api/notes/" + n["id"]).json()["updated_at"] == n["expected_updated_at"]
    assert not bob.get(ROOT, headers=BOB).json()["items"]


def test_bulk_metadata_is_atomic_and_conflict_checked(clients):
    alice, bob, _ = clients
    first, second, other = create(alice), create(alice), create(bob)
    assert change(alice, first, other, pinned=True).status_code == 404
    assert change(alice, first, first, pinned=True).status_code == 422
    assert change(alice, first, tags=["a,b"]).status_code == 422
    assert change(alice, first, tags=["  "]).status_code == 422
    assert change(alice, first).status_code == 422
    assert not alice.get(ROOT, headers=ALICE).json()["items"]
    assert change(alice, first, second, tags=["Git", "git", "学习"], favorite=True, pinned=True).status_code == 204
    first["revision"] += 1
    assert change(alice, first, second, tags=["替换"]).status_code == 409
    assert change(alice, first, tags=["工作", "GIT"], tag_mode="add", pinned=False).status_code == 204
    first["revision"] += 1
    assert change(alice, first, tags=["学习"], tag_mode="remove").status_code == 204
    items = {item["id"]: item for item in alice.get(ROOT, headers=ALICE).json()["items"]}
    assert items[first["id"]]["tags"] == ["Git", "工作"]
    assert items[first["id"]]["favorite"] and not items[first["id"]]["pinned"]
    assert items[second["id"]]["tags"] == ["Git", "学习"] and items[second["id"]]["pinned"]
    assert change(alice, {**first, "revision": 3}, tags=[str(i) for i in range(30)], tag_mode="add").status_code == 422


@pytest.mark.parametrize("path", ["/export", "/delete"])
def test_invalid_selections_never_allow_partial_export_or_delete(clients, path):
    alice, bob, _ = clients
    n, m, other = create(alice), create(alice), create(bob)
    for invalid, status in ((other, 404), ({**m, "expected_updated_at": "old"}, 409), ({**m, "revision": 1}, 409)):
        response = alice.post(ROOT + path, headers=ALICE, json={"notes": [n, invalid]})
        assert response.status_code == status and "秘密" not in response.text
        assert len(alice.get("/api/notes").json()) == 2


def test_export_markdown_then_delete_only_selected_copies_with_their_metadata_and_jobs(clients):
    alice = clients[0]
    title = "../CON:文件"
    first, second, keep = create(alice, title), create(alice, title), create(alice, title)
    assert change(alice, first, second, favorite=True).status_code == 204
    payload = {"notes": [{**note, "revision": 1} for note in (first, second)]}
    result = alice.post(ROOT + "/export", json=payload, headers=ALICE)
    assert result.status_code == 200 and result.headers["content-type"] == "application/zip"
    with ZipFile(BytesIO(result.content)) as archive:
        assert len(set(archive.namelist())) == 2
        for file in archive.namelist():
            assert file.endswith(".md") and "/" not in file and ":" not in file
            assert archive.read(file).decode() == "# " + title + "\n秘密"
    task_id = alice.post("/api/tasks", json={"url": "https://www.bilibili.com/video/BV1xx411c7mD/"}).json()["id"]
    with closing(notes._connect()) as db, db:
        db.execute("UPDATE tasks SET note_id=?,status='completed' WHERE id=?", (first["id"], task_id))
    assert alice.post(ROOT + "/delete", json=payload, headers=ALICE).status_code == 204
    assert [n["id"] for n in alice.get("/api/notes").json()] == [keep["id"]]
    assert alice.get("/api/tasks").json() == []
    assert alice.get(ROOT, headers=ALICE).json()["items"] == []
