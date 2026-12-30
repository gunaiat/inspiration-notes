"""Private subtitle previews share validation and range selection with generation."""

import pytest

from app import bilibili
from app.linked_subtitles import inspect_subtitle


PATH = "/api/tasks/inspect-subtitle"
ALICE = {"X-Expected-Account": "alice@example.com"}


def test_unknown_duration_includes_latest_cue_even_out_of_order():
    subtitle = "[00:01:02] 结尾\n[00:00:01] 开头\n[00:00:01] 开头"
    result = inspect_subtitle(subtitle, 0)
    assert result["duration"] == 63
    assert result["text"] == "[00:00:01] 开头\n[00:01:02] 结尾"
    assert result["quality"]["duplicates"] == result["quality"]["out_of_order"] == 1
    assert [gap["kind"] for gap in result["quality"]["gaps"]] == ["middle"]


def test_long_subtitle_obeys_same_half_open_ranges_as_remote_sources():
    subtitle = "[00:00:10] 前\n[00:00:11] 起点\n[00:00:15] 终点\n[02:00:40] 后\n[03:00:00] 越界"
    with pytest.raises(bilibili.VideoError, match="2 小时"):
        inspect_subtitle(subtitle, 10800)
    result = inspect_subtitle(subtitle, 10800, ((11, 15), (7240, 7241)))
    assert result["text"] == result["sample"] == "[00:00:11] 起点\n[02:00:40] 后"
    assert result["quality"]["out_of_bounds"] == 1
    assert not result["quality"]["gaps"]
    with pytest.raises(bilibili.VideoError, match="没有可用字幕"):
        inspect_subtitle(subtitle, 10800, ((20, 30),))


@pytest.mark.parametrize("text", [
    "", "[01:00] 短时间", "[00:60:00] 时间错误", "[00:00:61] 时间错误", "[00:00:01]   ",
    "[00:00:01] 正文\n缺少时间", "[00:00:00] a\x00b", "[00:00:00] " + "a" * 240000,
])
def test_invalid_cues_never_reach_generation(text):
    with pytest.raises(bilibili.VideoError):
        inspect_subtitle(text, 300)


def test_inspection_requires_same_account_and_returns_only_a_sample(clients):
    alice, bob, guest = clients
    data = {"text": "[00:00:01] " + "甲" * 450 + "\n[00:00:03] secret", "duration": 180, "ranges": [[1, 180]]}
    assert guest.post(PATH, headers=ALICE, json=data).status_code == 401
    assert bob.post(PATH, headers=ALICE, json=data).status_code == 409
    assert alice.post(PATH, json=data).status_code == 422
    assert alice.post(PATH, headers={**ALICE, "Origin": "https://example.com"}, json=data).status_code == 403
    response = alice.post(PATH, headers=ALICE, json=data)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "secret" not in response.text
    result = response.json()
    assert set(result) == {"duration", "sample", "quality"}
    assert result["quality"]["count"] == 2 and len(result["sample"]) <= 420
    assert not alice.get("/api/tasks").json()
    assert alice.get("/api/ai/status").json()["calls"] == 0
    for changes in ({"duration": True}, {"text": "secret"}, {"ranges": [[1, 60], [45, 90]]},
                    {"ranges": [[0, 181]]}, {"ranges": [["0", 160]]}, {"extra": "secret"}):
        error = alice.post(PATH, json={**data, **changes}, headers=ALICE)
        assert error.status_code == 422
        assert "secret" not in error.text
