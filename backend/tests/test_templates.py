"""Custom Markdown templates are versioned and scoped to the signed-in account."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from app import timestamps


URL = "/api/templates"
PAYLOAD = {"name": "读书笔记", "content": "\n# 摘录\n\n{{content}}\n\n## 我的想法\n  "}


def test_template_lifecycle_and_ordering(clients):
    alice, _, _ = clients
    assert alice.get(URL).json() == []
    response = alice.post(URL, json={**PAYLOAD, "name": "  读书笔记  "})
    assert response.status_code == 201
    first = response.json()
    assert set(first) == {"id", "name", "content", "created_at", "updated_at"}
    assert first["name"] == PAYLOAD["name"]
    assert first["content"] == PAYLOAD["content"]
    assert first["created_at"] == first["updated_at"]

    # Duplicate names and templates without a placeholder are both valid.
    second = alice.post(URL, json={**PAYLOAD, "content": "## 书名\n"}).json()
    assert alice.get(URL).json() == [second, first]
    item = f"{URL}/{first['id']}"
    edited = alice.put(item, json={"name": "  摘录 ", "content": "# 摘录\n", "expected_updated_at": first["updated_at"]})
    assert edited.status_code == 200
    updated = edited.json()
    assert updated == {**first, "name": "摘录", "content": "# 摘录\n", "updated_at": updated["updated_at"]}
    assert updated["updated_at"] > first["updated_at"]
    assert alice.get(URL).json() == [updated, second]
    version = {"expected_updated_at": updated["updated_at"]}
    deleted = alice.delete(item, params=version)
    assert deleted.status_code == 204 and deleted.content == b""
    assert alice.delete(item, params=version).status_code == 404
    assert alice.put(item, json={**PAYLOAD, **version}).status_code == 404
    assert alice.get(URL).json() == [second]


def test_template_validation(clients):
    alice, _, _ = clients
    boundary = {"name": "字" * 60, "content": "字" * 20_000}
    template = alice.post(URL, json={**boundary, "name": " " + boundary["name"]}).json()
    assert template["name"] == boundary["name"]
    assert template["content"] == boundary["content"]
    item = f"{URL}/{template['id']}"
    for invalid in (
        {"name": " \t\n"},
        {"name": "字" * 61},
        {"name": 42},
        {"content": ""},
        {"content": "\n\t　"},
        {"content": "{{content}}\n{{content}}"},
        {"content": "字" * 20_001},
        {"content": 42},
    ):
        payload = {**PAYLOAD, **invalid}
        assert alice.post(URL, json=payload).status_code == 422
        assert alice.put(item, json={**payload, "expected_updated_at": template["updated_at"]}).status_code == 422
    assert alice.put(item, json=PAYLOAD).status_code == 422
    assert alice.delete(item).status_code == 422
    assert alice.get(URL).json() == [template]


def test_template_access_guards_and_isolation(clients):
    alice, bob, guest = clients
    template = alice.post(URL, json=PAYLOAD, headers={"X-Expected-Account": "alice@example.com"}).json()
    item = f"{URL}/{template['id']}"
    version = {"expected_updated_at": template["updated_at"]}
    edit = {"name": "改名", "content": "覆盖", **version}
    assert bob.get(URL).json() == []
    assert bob.put(item, json=edit).status_code == 404
    assert bob.delete(item, params=version).status_code == 404
    for client, headers, expected in (
        (guest, {}, 401),
        (alice, {"Origin": "https://attacker.example"}, 403),
        (alice, {"X-Expected-Account": "bob@example.com"}, 409),
    ):
        assert client.get(URL, headers=headers).status_code == expected
        assert client.post(URL, json=PAYLOAD, headers=headers).status_code == expected
        assert client.put(item, json=edit, headers=headers).status_code == expected
        assert client.delete(item, params=version, headers=headers).status_code == expected
    assert alice.get(URL).json() == [template]


def test_simultaneous_edits_and_stale_delete(clients, monkeypatch):
    alice, _, other_tab = clients
    other_tab.cookies.update(alice.cookies)
    template = alice.post(URL, json=PAYLOAD).json()
    item = f"{URL}/{template['id']}"
    version = {"expected_updated_at": template["updated_at"]}
    monkeypatch.setattr(timestamps, "now", lambda: template["updated_at"])
    barrier = Barrier(2)

    def edit(client, content):
        barrier.wait(timeout=5)
        return client.put(item, json={**PAYLOAD, **version, "content": content})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(edit, [alice, other_tab], ["标签页一", "标签页二"]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r.json() for r in responses if r.status_code == 200)
    assert winner["updated_at"] > template["updated_at"]
    assert alice.delete(item, params=version).status_code == 409
    assert alice.get(URL).json() == [winner]
