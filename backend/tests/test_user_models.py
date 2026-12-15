"""Account model settings use real sessions, temporary keys and offline discovery."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from app import bailian, model_http, settings, user_models
from app.database import connect
from app.private_file import create_private_file
from app.user_models import ModelConfig

URL = "/api/me/model"
MODELS = URL + "/models"
ALICE = {"X-Expected-Account": "alice@example.com"}
BOB = {"X-Expected-Account": "bob@example.com"}
SYSTEM_KEY = "test-private-system-key"
KEY = "test-private-personal-key"
ASR_KEY = "test-private-speech-key"
DEEPSEEK = {"version": 0, "provider": "deepseek", "base_url": "https://api.deepseek.com"}
CUSTOM = {"version": 0, "provider": "custom", "base_url": "https://api.example.com/openai/v1"}
DEFAULTS = {
    **DEEPSEEK, "enabled": False, "model": "deepseek-flash", "api_key_set": False,
    "system_configured": True, "system_model": "system-model",
}
CHOICE = {**CUSTOM, "enabled": True, "model": "org/model:latest"}
SAVE = {**CHOICE, "api_key": KEY}
ASR = {"base_url": "https://speech.example.com/v1", "model": "whisper-1"}
BAILIAN = {"model": "qwen-audio-3.1-asr-flash"}


@pytest.fixture(autouse=True)
def upstream(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", SYSTEM_KEY)
    monkeypatch.setenv("INSPIRATION_AI_MODEL", "system-model")
    discover = AsyncMock(return_value=["org/model:latest", "other"])
    monkeypatch.setattr(model_http, "list_models", discover)
    return discover


def _owner(headers):
    with closing(connect()) as db:
        return db.execute("SELECT id FROM auth_users WHERE email=?", (headers["X-Expected-Account"],)).fetchone()["id"]


def test_only_local_signed_in_expected_account_can_read_write_and_discover(clients, upstream):
    alice, bob, guest = clients
    for client, headers, status in (
        (guest, ALICE, 401), (alice, {}, 422), (bob, ALICE, 409),
        (alice, {**ALICE, "Origin": "https://attacker.example"}, 403),
    ):
        assert client.get(URL, headers=headers).status_code == status
        assert client.put(URL, headers=headers, json=SAVE).status_code == status
        assert client.post(MODELS, headers=headers, json={**CUSTOM, "api_key": KEY}).status_code == status
    upstream.assert_not_awaited()
    assert alice.get(URL, headers=ALICE).json() == DEFAULTS


def test_account_encryption_and_system_fallback(clients):
    alice, bob, _ = clients
    path = Path(os.environ["INSPIRATION_NOTES_DB_PATH"])
    key_path = Path(str(path) + ".models.key")
    owner = _owner(ALICE)
    assert user_models.configuration(owner) == ModelConfig(SYSTEM_KEY, "system-model", None, 0)
    assert not key_path.exists()
    saved = alice.put(URL, headers=ALICE, json={**SAVE, "base_url": CUSTOM["base_url"] + "/"})
    assert saved.status_code == 200 and saved.headers["cache-control"] == "no-store"
    assert saved.json() == {**DEFAULTS, **CHOICE, "version": 1, "api_key_set": True}
    loaded = alice.get(URL, headers=ALICE)
    assert loaded.headers["cache-control"] == "no-store" and loaded.json() == saved.json()
    assert user_models.configuration(owner) == ModelConfig(KEY, CHOICE["model"], CUSTOM["base_url"], 1)
    assert bob.get(URL, headers=BOB).json() == DEFAULTS
    assert user_models.configuration(_owner(BOB)) == ModelConfig(SYSTEM_KEY, "system-model", None, 0)
    assert settings.ai_configuration() == (SYSTEM_KEY, "system-model")
    for secret in (KEY.encode(), SYSTEM_KEY.encode(), key_path.read_bytes()):
        assert secret not in path.read_bytes() and secret not in saved.content + loaded.content
    if os.name != "nt":
        assert key_path.stat().st_mode & 0o077 == 0

    disabled = alice.put(URL, headers=ALICE, json={**CHOICE, "version": 1, "enabled": False})
    assert disabled.json()["api_key_set"] and not disabled.json()["enabled"]
    assert user_models.configuration(owner) == ModelConfig(SYSTEM_KEY, "system-model", None, 2)
    assert alice.put(URL, headers=ALICE, json={**CHOICE, "version": 2, "model": "other"}).status_code == 200
    assert user_models.configuration(owner) == ModelConfig(KEY, "other", CUSTOM["base_url"], 3)
    assert alice.put(URL, headers=ALICE, json={**CHOICE, "version": 3, "api_key": ""}).status_code == 422
    cleared = alice.put(URL, headers=ALICE, json={**CHOICE, "version": 3, "enabled": False, "api_key": ""})
    assert not cleared.json()["api_key_set"]
    assert alice.put(URL, headers=ALICE, json={**CHOICE, "version": 4}).status_code == 422


def test_discovery_only_uses_personal_keys_and_cannot_modify_settings(clients, upstream):
    alice, bob, _ = clients
    assert alice.post(MODELS, headers=ALICE, json=CUSTOM).status_code == 422
    assert alice.put(URL, headers=ALICE, json=CHOICE).status_code == 422
    assert alice.put(URL, headers=ALICE, json=SAVE).status_code == 200
    assert bob.post(MODELS, headers=BOB, json=CUSTOM).status_code == 422
    assert alice.post(MODELS, headers=ALICE, json=CUSTOM).status_code == 409
    assert alice.post(MODELS, headers=ALICE, json={**CUSTOM, "version": 1, "api_key": ""}).status_code == 422
    for changed in (DEEPSEEK, {**CUSTOM, "base_url": CUSTOM["base_url"] + "/v2"}):
        request = {**changed, "version": 1}
        assert alice.post(MODELS, headers=ALICE, json=request).status_code == 422
        assert alice.put(URL, headers=ALICE, json={**CHOICE, **request}).status_code == 422
    upstream.assert_not_awaited()
    response = alice.post(MODELS, headers=ALICE, json={**DEEPSEEK, "version": 1, "api_key": "draft-key"})
    upstream.assert_awaited_once_with(DEEPSEEK["base_url"], "draft-key")
    assert response.json() == {"models": upstream.return_value} and response.headers["cache-control"] == "no-store"
    assert alice.post(MODELS, headers=ALICE, json={**CUSTOM, "version": 1}).status_code == 200
    upstream.assert_awaited_with(CUSTOM["base_url"], KEY)
    assert user_models.configuration(_owner(ALICE)) == ModelConfig(KEY, CHOICE["model"], CUSTOM["base_url"], 1)
    upstream.side_effect = model_http.ProviderError("模型服务鉴权失败。", "auth")
    response = alice.post(MODELS, headers=ALICE, json={**CUSTOM, "version": 1})
    assert response.status_code == 502 and KEY not in response.text and SYSTEM_KEY not in response.text
    assert response.headers["X-Model-Error"] == "auth"


def test_personal_asr_is_optional_account_scoped_and_independent_of_text(clients, monkeypatch):
    alice, bob, _ = clients
    owner = _owner(ALICE)
    system = ModelConfig(SYSTEM_KEY, BAILIAN["model"], None, 0)
    assert user_models.asr_configuration(owner) == system
    assert alice.put(URL, headers=ALICE, json=SAVE).status_code == 200
    assert user_models.asr_configuration(owner) == ModelConfig(SYSTEM_KEY, BAILIAN["model"], None, 1)
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    assert not user_models.asr_configuration(owner).api_key
    # A text key is never implicitly reused, even for a service at the same address.
    asr = {**ASR, "base_url": CUSTOM["base_url"]}
    for choice in (asr, BAILIAN):
        assert alice.put(URL, headers=ALICE, json={**CHOICE, "version": 1, "asr": choice}).status_code == 422
    result = alice.put(URL, headers=ALICE, json={**CHOICE, "version": 1, "asr": {**BAILIAN, "api_key": ASR_KEY}})
    assert result.status_code == 200 and result.json()["asr"] == BAILIAN
    assert alice.get(URL, headers=ALICE).json() == result.json()
    assert user_models.asr_configuration(owner, expected_version=2) == ModelConfig(
        ASR_KEY, BAILIAN["model"], None, 2, personal_asr=True,
    )
    with pytest.raises(HTTPException) as stale:
        user_models.asr_configuration(owner, expected_version=1)
    assert stale.value.status_code == 409
    assert user_models.configuration(owner) == ModelConfig(KEY, CHOICE["model"], CUSTOM["base_url"], 2)
    assert "asr" not in bob.get(URL, headers=BOB).json()
    assert not user_models.asr_configuration(_owner(BOB)).api_key
    assert ASR_KEY not in result.text and ASR_KEY not in repr(user_models.asr_configuration(owner))
    assert ASR_KEY.encode() not in Path(os.environ["INSPIRATION_NOTES_DB_PATH"]).read_bytes()

    # Hiding both personal models preserves the choice for later, but stops using either key.
    monkeypatch.setenv("DASHSCOPE_API_KEY", SYSTEM_KEY)
    disabled = alice.put(URL, headers=ALICE, json={**CHOICE, "enabled": False, "version": 2})
    assert disabled.json()["asr"] == BAILIAN
    assert user_models.asr_configuration(owner) == ModelConfig(SYSTEM_KEY, BAILIAN["model"], None, 3)
    enabled = alice.put(URL, headers=ALICE, json={**CHOICE, "version": 3, "asr": {"model": "other-timed-model"}})
    assert enabled.json()["asr"] == {"model": "other-timed-model"}
    assert user_models.asr_configuration(owner) == ModelConfig(ASR_KEY, "other-timed-model", None, 4, personal_asr=True)
    reset = alice.put(URL, headers=ALICE, json={**CHOICE, "version": 4, "asr": None})
    assert reset.status_code == 200 and "asr" not in reset.json()
    assert user_models.asr_configuration(owner) == ModelConfig(SYSTEM_KEY, BAILIAN["model"], None, 5)
    assert alice.put(URL, headers=ALICE, json={**CHOICE, "version": 5, "asr": BAILIAN}).status_code == 422


def test_asr_discovery_requires_its_own_credential_and_matching_custom_base(clients, upstream):
    alice, bob, _ = clients
    owner = _owner(ALICE)
    request = {**CUSTOM, "target": "asr", "base_url": ASR["base_url"]}
    assert alice.post(MODELS, headers=ALICE, json=request).status_code == 422
    assert alice.post(MODELS, headers=ALICE, json={**request, "api_key": ASR_KEY}).status_code == 200
    upstream.assert_awaited_once_with(ASR["base_url"], ASR_KEY)
    assert user_models.asr_configuration(owner).api_key == SYSTEM_KEY
    result = alice.put(URL, headers=ALICE, json={
        **SAVE, "asr": {**ASR, "base_url": ASR["base_url"] + "/", "api_key": ASR_KEY},
    })
    assert result.json()["asr"] == ASR and ASR_KEY not in result.text
    assert user_models.asr_configuration(owner) == ModelConfig(ASR_KEY, ASR["model"], ASR["base_url"], 1, personal_asr=True)
    assert alice.post(MODELS, headers=ALICE, json=request).status_code == 409
    assert bob.post(MODELS, headers=BOB, json=request).status_code == 422
    request["version"] = 1
    for changes in ({"base_url": CUSTOM["base_url"]}, {"provider": "deepseek", "base_url": DEEPSEEK["base_url"]},
                    {"base_url": ASR["base_url"] + "/" + KEY, "api_key": ASR_KEY},
                    {"target": "text", "base_url": CUSTOM["base_url"] + "/" + ASR_KEY, "api_key": KEY},
                    {"base_url": ASR["base_url"] + "/v2"}, {"api_key": ""}, {"target": "text"}, {"target": "unknown"}):
        assert alice.post(MODELS, headers=ALICE, json={**request, **changes}).status_code == 422
    for changed in (BAILIAN, {**ASR, "base_url": ASR["base_url"] + "/v2"}, {**ASR, "api_key": ""}):
        assert alice.put(URL, headers=ALICE, json={**CHOICE, "version": 1, "asr": changed}).status_code == 422
    assert upstream.await_count == 1
    assert alice.post(MODELS, headers=ALICE, json=request).status_code == 200
    upstream.assert_awaited_with(ASR["base_url"], ASR_KEY)
    assert alice.post(MODELS, headers=ALICE, json={**CUSTOM, "version": 1}).status_code == 200
    upstream.assert_awaited_with(CUSTOM["base_url"], KEY)
    reset = alice.put(URL, headers=ALICE, json={**CHOICE, "enabled": False, "version": 1, "api_key": ""})
    assert reset.status_code == 200 and not reset.json()["api_key_set"] and "asr" not in reset.json()
    assert alice.post(MODELS, headers=ALICE, json={**request, "version": 2}).status_code == 422


def test_asr_invalid_settings_cannot_expose_either_key(clients, upstream):
    alice = clients[0]
    for change in (
        {"model": ""}, {"model": "bad id"}, {"model": KEY}, {"model": ASR_KEY}, {"model": "a" * 201},
        {"base_url": "http://localhost"}, {"base_url": "https://127.0.0.1"}, {"base_url": ""},
        {"base_url": f"{ASR['base_url']}/{KEY}"}, {"base_url": f"{ASR['base_url']}/{ASR_KEY}"},
        {"api_key": ASR_KEY + "\n"}, {"api_key": None}, {"api_key": "a" * 513}, {"owner_id": _owner(BOB)},
    ):
        result = alice.put(URL, headers=ALICE, json={**SAVE, "asr": {**ASR, "api_key": ASR_KEY, **change}})
        assert result.status_code == 422 and ASR_KEY not in result.text and KEY not in result.text
    for change in ({"model": ASR_KEY}, {"base_url": f"{CUSTOM['base_url']}/{ASR_KEY}"}):
        result = alice.put(URL, headers=ALICE, json={**SAVE, **change, "asr": {**ASR, "api_key": ASR_KEY}})
        assert result.status_code == 422 and ASR_KEY not in result.text and KEY not in result.text
    upstream.assert_not_awaited()
    assert alice.get(URL, headers=ALICE).json() == DEFAULTS


def test_deepseek_preset_and_provider_change_need_explicit_key(clients, upstream, monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    alice = clients[0]
    preset = {**DEEPSEEK, "enabled": True, "model": "deepseek-flash"}
    result = alice.put(URL, headers=ALICE, json={**preset, "api_key": KEY})
    assert result.json()["api_key_set"] and not result.json()["system_configured"]
    assert user_models.configuration(_owner(ALICE)) == ModelConfig(KEY, preset["model"], DEEPSEEK["base_url"], 1)
    change = {**DEEPSEEK, "version": 1, "provider": "custom"}
    assert alice.post(MODELS, headers=ALICE, json=change).status_code == 422
    assert alice.put(URL, headers=ALICE, json={**preset, **change}).status_code == 422
    upstream.assert_not_awaited()
    replacement = {**preset, **change, "api_key": "replacement-key"}
    assert alice.put(URL, headers=ALICE, json=replacement).status_code == 200
    assert user_models.configuration(_owner(ALICE)).api_key == "replacement-key"


def test_invalid_inputs_never_echo_credentials(clients, upstream):
    alice = clients[0]
    for change in (
        {"provider": "deepseek"}, {"provider": "unknown"}, {"base_url": "https://private:secret@example.com/v1"},
        {"base_url": CUSTOM["base_url"] + "/" + KEY},
        {"version": True}, {"version": -1}, {"owner_id": _owner(BOB)}, {"api_key": KEY + "\n"},
        {"api_key": KEY * 50}, {"api_key": None}, {"api_key": KEY + " extra"}, {"system_model": "other"},
    ):
        for url, method, data in (
            (URL, alice.put, SAVE), (MODELS, alice.post, {**CUSTOM, "api_key": KEY}),
        ):
            result = method(url, headers=ALICE, json={**data, **change})
            assert result.status_code == 422 and KEY not in result.text and "secret" not in result.text
    for model in ("", "invalid model", "model\n", "x" * 201, "model/" + KEY):
        result = alice.put(URL, headers=ALICE, json={**SAVE, "model": model})
        assert result.status_code == 422 and KEY not in result.text
    upstream.assert_not_awaited()
    assert alice.get(URL, headers=ALICE).json() == DEFAULTS


def test_version_check_serializes_concurrent_first_save(clients):
    alice = clients[0]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(alice.put, URL, headers=ALICE, json=SAVE) for _ in range(2)]
        assert sorted(result.result().status_code for result in results) == [200, 409]
    assert alice.get(URL, headers=ALICE).json()["version"] == 1


def test_personal_model_drives_status_and_generation_without_granting_asr(clients, monkeypatch):
    alice, bob, _ = clients
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    calls = []
    stream = 'data: {"choices":[{"delta":{"content":"# 测试"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n'

    @asynccontextmanager
    async def personal(base_url, api_key, payload):
        calls.append((base_url, api_key, payload["model"]))
        yield httpx.Response(200, text=stream)

    @asynccontextmanager
    async def system(api_key, payload):
        calls.append((None, api_key, payload["model"]))
        yield httpx.Response(200, text=stream)

    monkeypatch.setattr(model_http, "request", personal)
    monkeypatch.setattr(bailian, "_dashscope", system)
    assert alice.put(URL, headers=ALICE, json=SAVE).status_code == 200
    result = alice.get("/api/ai/status", headers=ALICE)
    status = result.json()
    assert status["configured"] and status["personal"] and not status["asr_configured"]
    assert status["model_version"] == 1
    assert status["model"] == CHOICE["model"] and status["provider_host"] == "api.example.com"
    assert not bob.get("/api/ai/status", headers=BOB).json()["configured"]
    data = {"text": "测试原文"}
    headers = {**ALICE, "X-Expected-Model-Version": str(status["model_version"])}
    generated = alice.post("/api/ai/generate", headers=headers, json=data)
    assert json.loads(generated.text.splitlines()[-1]) == {"type": "done", "model": CHOICE["model"], "usage": None}
    assert calls == [(CUSTOM["base_url"], KEY, CHOICE["model"])]
    assert KEY not in result.text + generated.text
    assert alice.get("/api/ai/status", headers=ALICE).json()["calls"] == 1
    monkeypatch.setenv("DASHSCOPE_API_KEY", SYSTEM_KEY)
    assert alice.get("/api/ai/status", headers=ALICE).json()["asr_configured"]
    assert alice.put(URL, headers=ALICE, json={**CHOICE, "version": 1, "enabled": False}).status_code == 200
    status = alice.get("/api/ai/status", headers=ALICE).json()
    assert not status["personal"] and status["model"] == "system-model" and status["model_version"] == 2
    stale = alice.post("/api/ai/generate", headers=headers, json=data)
    assert stale.status_code == 409 and stale.json() == {"detail": "Model changed"}
    assert len(calls) == 1 and alice.get("/api/ai/status", headers=ALICE).json()["calls"] == 1
    headers["X-Expected-Model-Version"] = str(status["model_version"])
    generated = alice.post("/api/ai/generate", headers=headers, json=data)
    assert calls[-1] == (None, SYSTEM_KEY, "system-model")
    assert KEY not in generated.text and SYSTEM_KEY not in generated.text


def test_missing_key_cannot_be_recreated_and_ciphertext_is_bound_to_owner(clients, upstream):
    alice, bob, _ = clients
    key_path = Path(os.environ["INSPIRATION_NOTES_DB_PATH"] + ".models.key")
    assert alice.put(URL, headers=ALICE, json=SAVE).status_code == 200
    original = key_path.read_bytes()
    key_path.unlink()
    assert alice.get(URL, headers=ALICE).status_code == 503
    assert alice.put(URL, headers=ALICE, json={**SAVE, "version": 1}).status_code == 503
    assert bob.put(URL, headers=BOB, json=SAVE).status_code == 503
    assert not key_path.exists()
    create_private_file(key_path, original)
    assert alice.get(URL, headers=ALICE).status_code == 200
    with closing(connect()) as db, db:
        db.execute("INSERT INTO user_models SELECT ?, ciphertext FROM user_models", (_owner(BOB),))
    assert bob.get(URL, headers=BOB).status_code == 503
    assert bob.post(MODELS, headers=BOB, json={**CUSTOM, "version": 1}).status_code == 503
    upstream.assert_not_awaited()
