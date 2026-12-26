"""Offline Bilibili previews with real isolated users, note sources and system snapshots."""

from contextlib import closing

import httpx
import pytest

from app import bilibili, note_sources, notes, video_cache, video_preview
from app.database import connect


PREVIEW = "/api/tasks/preview"
ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}
BV = "BV1xx411c7mD"
URL = f"https://www.bilibili.com/video/{BV}/"
SHORT = "https://b23.tv/abc"
VIEW = {
    "bvid": BV, "aid": 3, "title": " 两节\n公开课  ", "owner": {"name": "讲师", "mid": "secret"},
    "pic": "http://i2.hdslb.com/bfs/archive/demo.jpg?token=secret",
    "pages": [
        {"cid": 11, "page": 1, "part": "上篇", "duration": 125},
        {"cid": 12, "page": 2, "part": "下篇", "duration": 314},
    ],
    "subtitle": {"list": [{"subtitle_url": "https://aisubtitle.hdslb.com/secret"}]},
}
PAYLOAD = {
    "url": URL, "template_id": "course", "note_type": "课程笔记", "template": "复习要点", "prompt_version": 2,
}


@pytest.fixture(autouse=True)
def network(monkeypatch):
    calls = []
    replies = []
    monkeypatch.setattr(video_preview, "_recent", {})

    def handler(request):
        calls.append(str(request.url))
        assert "authorization" not in request.headers and "cookie" not in request.headers
        assert request.url.path in ("/x/web-interface/view", "/abc")
        result = replies.pop(0)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, httpx.Response):
            return result
        return httpx.Response(200, json={"code": 0, "data": result})

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **options: httpx.MockTransport(handler))
    yield calls, replies
    assert not replies


def _post(client, headers=ALICE, **options):
    response = client.post(PREVIEW, headers=headers, json={**PAYLOAD, **options})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert "secret" not in response.text
    return response.json()


def _publish():
    source = note_sources.Source(
        url=URL, title="已保存公开课", duration=125, kind="captions", transcript="secret", template_id="course",
    )
    preset = video_cache.preset_key("course", "课程笔记", "复习要点", prompt_version=2)
    with closing(connect()) as db, db:
        video_cache.publish(db, source, preset, "cache-model", "# secret")
        video_cache.remember_alias(db, SHORT, URL)


def test_short_link_preview_and_part_switch_only_request_metadata(clients, network):
    alice, _, _ = clients
    calls, replies = network
    replies.extend([httpx.Response(302, headers={"location": "http://m.bilibili.com/video/av3?p=2&share=secret"}), VIEW])
    result = _post(alice, url=SHORT + "?from=secret")
    assert result == {
        "title": "两节 公开课", "author": "讲师", "cover": "https://i2.hdslb.com/bfs/archive/demo.jpg",
        "part": 2, "duration": 314, "url": URL + "?p=2",
        "parts": [
            {"part": 1, "title": "上篇", "duration": 125, "url": URL},
            {"part": 2, "title": "下篇", "duration": 314, "url": URL + "?p=2"},
        ],
        "cache": "none", "cache_model": None, "offline": False, "notes": [],
    }
    assert _post(alice, url=SHORT, template="不同模板")["part"] == 2
    assert _post(alice, url=BV)["duration"] == 125
    assert _post(alice, url=URL + "?p=2")["duration"] == 314
    assert calls == [SHORT, "https://api.bilibili.com/x/web-interface/view?aid=3"]
    assert not alice.get("/api/tasks").json()
    assert alice.get("/api/ai/status").json()["calls"] == 0


def test_preview_lets_user_switch_off_long_default_part(clients, network):
    alice = clients[0]
    network[1].append({**VIEW, "pages": [{**VIEW["pages"][0], "duration": 9001}, VIEW["pages"][1]]})
    result = alice.post(PREVIEW, json={"url": "av3"}, headers=ALICE).json()
    assert result["duration"] == 9001
    assert _post(alice, url=result["parts"][1]["url"])["duration"] == 314
    assert alice.post(PREVIEW, json={"url": URL + "?p=3"}, headers=ALICE).status_code == 422


def test_template_version_detail_and_one_off_model_determine_the_cache_hit(clients, network):
    alice, bob, _ = clients
    network[1].append(VIEW)
    assert _post(alice)["cache"] == "none"
    _publish()
    hit = _post(bob, BOB, url=f"http://m.bilibili.com/video/{BV}?p=1")
    assert (hit["cache"], hit["cache_model"]) == ("full", "cache-model")
    assert _post(alice, prompt_version=1)["cache"] == "source"
    assert _post(alice, detail="deep")["cache"] == "source"
    assert _post(alice, template="另一份模板")["cache_model"] is None
    assert _post(alice, model_mode="personal")["cache"] == "none"
    assert _post(alice, model_mode="system")["cache"] == "full"
    assert _post(alice, template_id="custom")["cache"] == "none"
    assert _post(alice, instructions="secret")["cache"] == "none"
    assert _post(alice, url=URL + "?p=2")["cache"] == "none"
    assert len(network[0]) == 1


def test_private_results_follow_current_note_ids_and_parts_even_after_task_removal(clients, network):
    alice, bob, _ = clients
    network[1].append(VIEW)
    original = alice.post("/api/notes", json={"title": "我修改过的标题", "content": "secret", "model": "personal"}).json()
    with closing(notes._connect()) as db, db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (original["id"],)).fetchone()[0]
        video = bilibili.Video("原始标题", URL + "?p=1", 125)
        note_sources.save(db, owner, original["id"], video, "secret", "captions", "technical")
    old = alice.post("/api/notes", json={"title": "旧文", "content": f"视频来源：<{URL.rstrip('/')}>\nsecret"}).json()
    assert not _post(bob, BOB)["notes"]
    assert not _post(alice, url=URL + "?p=2")["notes"]
    assert _post(alice)["notes"] == [
        {"id": old["id"], "title": "旧文", "updated_at": old["updated_at"], "model": None, "template_id": ""},
        {"id": original["id"], "title": "我修改过的标题", "updated_at": original["updated_at"],
         "model": "personal", "template_id": "technical"},
    ]
    deleted = alice.delete("/api/notes/" + original["id"], params={"expected_updated_at": original["updated_at"]})
    assert deleted.status_code == 204
    assert [item["id"] for item in _post(alice)["notes"]] == [old["id"]]


def test_network_error_falls_back_to_public_cache_or_own_notes_only(clients, network):
    alice, bob, _ = clients
    _publish()
    network[1].extend([httpx.ReadTimeout("secret"), httpx.ReadError("secret"), httpx.ReadError("secret")])
    cached = _post(alice, url=SHORT)
    assert cached["offline"] and cached["url"] == URL and cached["cache"] == "full"
    assert cached["cover"] == cached["author"] == ""
    page = URL + "?p=2"
    alice.post("/api/notes", json={"title": "旧文", "content": f"视频来源：<{page}>\nsecret"})
    local = _post(alice, url=page)
    assert local["offline"] and local["part"] == 2 and local["notes"][0]["title"] == "旧文"
    missing = bob.post(PREVIEW, json={"url": page}, headers=BOB)
    assert missing.status_code == 422 and "secret" not in missing.text


def test_legacy_av_notes_match_bv_but_do_not_override_linked_sources(clients, network):
    alice = clients[0]
    network[1].append(VIEW)
    url = "https://www.bilibili.com/video/av3?p=2"
    old = alice.post("/api/notes", json={"title": "往期", "content": f"视频来源：<{url}>\nsecret"}).json()
    assert not _post(alice)["notes"]
    assert _post(alice, url=URL + "?p=2")["notes"][0]["id"] == old["id"]
    task_id = alice.post("/api/tasks", json={"url": URL}).json()["id"]
    with closing(connect()) as db, db:
        db.execute("UPDATE tasks SET status='completed', note_id=? WHERE id=?", (old["id"], task_id))
    assert not _post(alice, url=url)["notes"]
    assert _post(alice)["notes"][0]["id"] == old["id"]


def test_public_metadata_expires_without_bypassing_access_checks(clients, network, monkeypatch):
    alice = clients[0]
    _publish()
    network[1].extend([VIEW, {**VIEW, "rights": {"pay": 1}}])
    monkeypatch.setattr(video_preview, "monotonic", lambda: 500)
    assert _post(alice)["part"] == 1
    monkeypatch.setattr(video_preview, "monotonic", lambda: 621)
    denied = alice.post(PREVIEW, json=PAYLOAD, headers=ALICE)
    assert denied.status_code == 422 and "公开播放" in denied.json()["detail"]


def test_account_version_and_link_guards_run_before_network(clients, network):
    alice, _, guest = clients
    assert guest.post(PREVIEW, json=PAYLOAD, headers=ALICE).status_code == 401
    assert alice.post(PREVIEW, json=PAYLOAD).status_code == 422
    assert alice.post(PREVIEW, json=PAYLOAD, headers=BOB).status_code == 409
    assert alice.post(PREVIEW, json=PAYLOAD, headers={**ALICE, "X-Expected-Model-Version": "99"}).status_code == 409
    unsafe = alice.post(PREVIEW, json={"url": "https://evil.org/secret"}, headers=ALICE)
    assert unsafe.status_code == 422 and "secret" not in unsafe.text
    assert not network[0]


@pytest.mark.parametrize("url", [
    "https://localhost/bfs/archive/car.jpg", "https://i0.hdslb.com@evil.org/bfs/archive/car.jpg",
    "https://i0.hdslb.com.evil.org/bfs/archive/car.jpg", "https://i0.hdslb.com:777/bfs/archive/car.jpg",
    "https://i0.hdslb.com/bfs/archive/car.svg", "javascript:alert(1)", None,
])
def test_only_public_cdn_cover_images_are_exposed(url):
    assert bilibili._cover(url) == ""
