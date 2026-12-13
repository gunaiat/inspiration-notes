"""OCR requests must use the saved image, expected account and selected system model."""

from contextlib import asynccontextmanager, closing
from unittest.mock import Mock

import httpx
import pytest

from app import bailian, frames, notes, settings

HEADERS = {"X-Expected-Account": "alice@example.com", "X-Vision-Model": "test-vision"}
KEY = "private-key-for-vision"


@pytest.fixture
def frame(clients, monkeypatch):
    note = clients[0].post("/api/notes", json={"title": "课件", "content": "测试"}).json()
    with closing(notes._connect()) as db:
        owner = db.execute("SELECT owner_id FROM notes WHERE id=?", (note["id"],)).fetchone()[0]
    with frames._store(owner, note["id"], write=True) as db:
        # OCR itself does not decode the input. Test storage and the HTTP boundary together.
        db.execute("INSERT INTO note_frames(id, note_id, seconds, kind, image, text) VALUES(?,?,?,?,?,?)",
                   ("picture", note["id"], 3, "manual", b"image", "旧结果"))
    monkeypatch.setattr(settings, "vision_configuration", lambda: (KEY, "test-vision"))
    return f"/api/notes/{note['id']}/frames/picture/recognize"


def fake_provider(monkeypatch, body):
    @asynccontextmanager
    async def serve(key, payload):
        assert key == KEY and payload["model"] == "test-vision"
        image = payload["messages"][0]["content"][0]
        assert image["image_url"]["url"] == "data:image/jpeg;base64,aW1hZ2U="
        assert "课件" not in str(payload)
        yield httpx.Response(200, content=body.encode())
    provider = Mock(side_effect=serve)
    monkeypatch.setattr(bailian, "_dashscope", provider)
    return provider


def test_ocr_cannot_charge_without_valid_ownership_or_when_configuration_changed(clients, frame, monkeypatch):
    alice, bob, guest = clients
    provider = fake_provider(monkeypatch, "")
    status = alice.get("/api/notes/vision/status", headers=HEADERS)
    assert status.json() == {"model": "test-vision"}
    assert status.headers["cache-control"] == "no-store"
    assert guest.post(frame, headers=HEADERS).status_code == 401
    assert bob.post(frame, headers={**HEADERS, "X-Expected-Account": "bob@example.com"}).status_code == 404
    assert bob.post(frame, headers=HEADERS).status_code == 409
    assert alice.post(frame, headers={"X-Vision-Model": "test-vision"}).status_code == 422
    assert alice.post(frame, headers={**HEADERS, "X-Vision-Model": "older"}).status_code == 409
    monkeypatch.setattr(settings, "vision_configuration", lambda: ("", ""))
    assert alice.post(frame, headers=HEADERS).status_code == 503
    provider.assert_not_called()
    assert alice.get("/api/ai/status").json()["calls"] == 0


def test_recognized_text_is_persisted_and_metered(clients, frame, monkeypatch):
    provider = fake_provider(monkeypatch, (
        'data: {"choices":[{"delta":{"content":"速度 = 路程 / 时间"},"finish_reason":"stop"}]}\n'
        'data: {"choices":[],"usage":{"prompt_tokens":9,"completion_tokens":7,"total_tokens":16}}\n'
        'data: [DONE]\n'
    ))
    alice = clients[0]
    result = alice.post(frame, headers=HEADERS)
    assert result.status_code == 200 and result.json()["text"] == "速度 = 路程 / 时间"
    assert alice.get(frame.rsplit("/", 2)[0], headers=HEADERS).json() == [result.json()]
    provider.assert_called_once()
    usage = alice.get("/api/ai/status").json()
    assert usage["calls"] == 1 and usage["total_tokens"] == 16


@pytest.mark.parametrize("value", [KEY, "不完整"])
def test_incomplete_and_reflected_content_do_not_replace_ocr(clients, frame, monkeypatch, value):
    fake_provider(monkeypatch, 'data: {"choices":[{"delta":{"content":"' + value + '"},"finish_reason":"stop"}]}\n'
                  + ('data: [DONE]\n' if value == KEY else ''))
    alice = clients[0]
    result = alice.post(frame, headers=HEADERS)
    assert result.status_code == 502 and value not in result.text
    assert alice.get(frame.rsplit("/", 2)[0], headers=HEADERS).json()[0]["text"] == "旧结果"
    assert alice.get("/api/ai/status").json()["calls"] == 1
