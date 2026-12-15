"""Exercise private settings with temporary databases and offline providers."""

from contextlib import closing
import json
import os
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from app import settings
from app.database import connect
from app.private_file import create_private_file

URL = "/api/admin/settings"
ACCOUNT = {"X-Expected-Account": "alice@example.com"}
KEY = "test-private-bailian-key"
PASSWORD = "test-private-smtp-password"
DEFAULTS = {
    "version": 0, "registration_enabled": True, "ai_model": "qwen-plus",
    "mail_backend": "disabled", "smtp_host": "", "smtp_port": 587, "smtp_security": "starttls",
    "smtp_from": "", "smtp_username": "",
}
SAVED = {
    **DEFAULTS, "registration_enabled": False, "ai_key": KEY,
    "ai_model": "qwen-flash", "mail_backend": "smtp", "smtp_host": "mail.example.com",
    "smtp_from": "mail@example.com", "smtp_username": "mail", "smtp_password": PASSWORD,
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in list(os.environ):
        if name.startswith("INSPIRATION_SMTP_") or name in ("DASHSCOPE_API_KEY", "INSPIRATION_AI_MODEL", "INSPIRATION_MAIL_BACKEND"):
            monkeypatch.delenv(name)

    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected external service call")

    monkeypatch.setattr(settings.smtplib, "SMTP", unexpected)
    monkeypatch.setattr(settings.smtplib, "SMTP_SSL", unexpected)
    monkeypatch.setattr(settings.httpx, "post", unexpected)


@pytest.fixture
def admin(clients):
    with closing(connect()) as db, db:
        db.execute("UPDATE auth_users SET is_admin=1 WHERE email='alice@example.com'")
    return clients[0]


def test_only_local_current_admin_can_read_change_or_test(admin, clients):
    _, bob, guest = clients
    for client, headers, status in (
        (guest, ACCOUNT, 401), (bob, {"X-Expected-Account": "bob@example.com"}, 403),
        (admin, {}, 422), (admin, {"X-Expected-Account": "other@example.com"}, 409),
        (admin, {**ACCOUNT, "Origin": "https://example.com"}, 403),
    ):
        assert client.get(URL, headers=headers).status_code == status
        assert client.put(URL, headers=headers, json=SAVED).status_code == status
        for test in ("test-smtp", "test-ai"):
            assert client.post(f"{URL}/{test}", headers=headers).status_code == status
    assert admin.get(URL, headers=ACCOUNT).json() == {**DEFAULTS, "ai_key_set": False, "smtp_password_set": False}
    for test in ("test-smtp", "test-ai"):
        assert admin.post(f"{URL}/{test}", headers=ACCOUNT).status_code == 422


def test_obsolete_settings_are_removed_without_losing_settings(admin):
    public = admin.put(URL, headers=ACCOUNT, json=SAVED).json()
    with closing(connect()) as db, db:
        cipher = settings.local_cipher(db)
        legacy = {**SAVED, "version": 1, "upload_limit_mb": 2, "vision_model": "qwen3-vl-plus"}
        db.execute("UPDATE admin_settings SET ciphertext=?", (cipher.encrypt(json.dumps(legacy).encode()),))
    assert admin.get(URL, headers=ACCOUNT).json() == public
    assert "upload_limit_mb" not in public
    del public["ai_key_set"], public["smtp_password_set"]
    assert admin.put(URL, headers=ACCOUNT, json=public).status_code == 200
    with closing(connect()) as db:
        snapshot = json.loads(cipher.decrypt(db.execute("SELECT ciphertext FROM admin_settings").fetchone()[0]))
    assert "upload_limit_mb" not in snapshot and "vision_model" not in snapshot
    assert snapshot["ai_key"] == KEY and snapshot["smtp_password"] == PASSWORD


def test_encryption_versioning_audit_and_key_loss(admin):
    db_path = Path(os.environ["INSPIRATION_NOTES_DB_PATH"])
    key_path = Path(str(db_path) + ".settings.key")
    assert not key_path.exists()
    response = admin.put(URL, headers=ACCOUNT, json=SAVED)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    public = response.json()
    assert public["version"] == 1 and public["ai_key_set"] and public["smtp_password_set"]
    assert "ai_key" not in public and "smtp_password" not in public
    assert admin.get(URL, headers=ACCOUNT).json() == public
    assert not settings.registration_enabled()
    assert settings.ai_configuration() == (KEY, "qwen-flash")
    assert admin.post("/api/auth/request-code", json={"email": "new@example.com"}).status_code == 403
    assert admin.put(URL, headers=ACCOUNT, json=DEFAULTS).status_code == 409
    key = key_path.read_bytes()
    with pytest.raises(FileExistsError):
        create_private_file(key_path, b"replacement")
    if os.name != "nt":
        assert key_path.stat().st_mode & 0o077 == 0
    for secret in (KEY.encode(), PASSWORD.encode(), key):
        assert secret not in response.content and secret not in db_path.read_bytes()
    with closing(connect()) as db:
        assert [row["action"] for row in db.execute("SELECT action FROM admin_events")] == ["settings_saved"]
    key_path.unlink()
    assert admin.get(URL, headers=ACCOUNT).status_code == 503
    assert admin.put(URL, headers=ACCOUNT, json={**SAVED, "version": 1}).status_code == 503
    assert not key_path.exists()
    create_private_file(key_path, settings.Fernet.generate_key())
    assert admin.get(URL, headers=ACCOUNT).status_code == 503
    key_path.write_bytes(key)
    assert admin.get(URL, headers=ACCOUNT).json() == public


def test_environment_fallback_retention_target_binding_and_explicit_clear(admin, monkeypatch):
    for name, value in {
        "DASHSCOPE_API_KEY": KEY, "INSPIRATION_MAIL_BACKEND": "smtp", "INSPIRATION_SMTP_HOST": SAVED["smtp_host"],
        "INSPIRATION_SMTP_USERNAME": "mail", "INSPIRATION_SMTP_FROM": SAVED["smtp_from"],
        "INSPIRATION_SMTP_PASSWORD": PASSWORD,
    }.items():
        monkeypatch.setenv(name, value)
    response = admin.get(URL, headers=ACCOUNT)
    assert KEY not in response.text and PASSWORD not in response.text
    update = response.json()
    assert update.pop("ai_key_set") and update.pop("smtp_password_set")
    for version in (0, 1):
        update["version"] = version
        for name, value in (("smtp_host", "other.example.com"), ("smtp_port", 465),
                            ("smtp_username", "other"), ("smtp_security", "ssl")):
            changed = admin.put(URL, headers=ACCOUNT, json={**update, name: value})
            assert changed.status_code == 422
        if version == 0:
            assert admin.put(URL, headers=ACCOUNT, json=update).status_code == 200
    assert settings.ai_configuration() == (KEY, "qwen-plus")
    cleared = admin.put(URL, headers=ACCOUNT, json={**update, "ai_key": "", "smtp_password": "", "smtp_username": ""})
    assert not cleared.json()["ai_key_set"] and not cleared.json()["smtp_password_set"]
    assert settings.ai_configuration() == ("", "qwen-plus")


def test_invalid_payloads_never_echo_credentials(admin):
    for change in (
        {"upload_limit_mb": 2}, {"smtp_port": 0}, {"smtp_security": "plain"},
        {"smtp_username": ""}, {"smtp_from": "invalid"}, {"smtp_host": "smtp://server"},
        {"ai_key": None}, {"ai_model": "https://example.com/"}, {"vision_model": "bad/id"}, {"endpoint": "https://example.com"},
        {"smtp_password": PASSWORD + "\n"}, {"ai_key": KEY + "\r\n"},
    ):
        response = admin.put(URL, headers=ACCOUNT, json={**SAVED, **change})
        assert response.status_code == 422
        assert KEY not in response.text and PASSWORD not in response.text
    assert admin.get(URL, headers=ACCOUNT).json()["version"] == 0


def test_console_and_disabled_modes_never_send_mail(admin, monkeypatch, capsys):
    monkeypatch.setenv("INSPIRATION_MAIL_BACKEND", "console")
    assert settings.send_code("new@example.com", "123456") == "console"
    assert "123456" in capsys.readouterr().out
    assert admin.put(URL, headers=ACCOUNT, json=DEFAULTS).status_code == 200
    with pytest.raises(RuntimeError):
        settings.send_code("new@example.com", "111111")
    assert not capsys.readouterr().out


def test_smtp_targets_only_admin_and_saved_config_changes_apply_to_codes(admin, monkeypatch):
    client = Mock()
    client.__enter__ = Mock()
    client.__exit__ = Mock(return_value=False)
    starttls = Mock(return_value=client)
    secure = Mock(return_value=client)
    monkeypatch.setattr(settings.smtplib, "SMTP", starttls)
    monkeypatch.setattr(settings.smtplib, "SMTP_SSL", secure)
    assert admin.put(URL, headers=ACCOUNT, json=SAVED).status_code == 200
    test = URL + "/test-smtp"
    assert admin.post(test, headers=ACCOUNT, json={"to": "other@example.com"}).status_code == 204
    starttls.assert_called_once_with(SAVED["smtp_host"], 587, timeout=10)
    assert [call[0] for call in client.method_calls] == ["starttls", "login", "send_message"]
    client.login.assert_called_once_with("mail", PASSWORD)
    message = client.send_message.call_args.args[0]
    assert str(message["To"]) == "alice@example.com" and str(message["From"]) == "mail@example.com"
    updated = {**SAVED, "version": 1, "smtp_security": "ssl", "smtp_port": 465, "smtp_password": "updated"}
    assert admin.put(URL, headers=ACCOUNT, json=updated).status_code == 200
    assert settings.send_code("bob@example.com", "123456") == "smtp"
    assert secure.call_args.args == (SAVED["smtp_host"], 465)
    client.login.assert_called_with("mail", "updated")
    message = client.send_message.call_args.args[0]
    assert "注册验证码" in str(message["Subject"])
    assert str(message["To"]) == "bob@example.com" and "123456" in message.get_content()
    client.login.side_effect = RuntimeError(PASSWORD)
    response = admin.post(test, headers=ACCOUNT)
    assert response.status_code == 502 and PASSWORD not in response.text


def test_ai_probe_only_sends_a_fixed_minimal_prompt(admin, monkeypatch):
    assert admin.put(URL, headers=ACCOUNT, json=SAVED).status_code == 200
    post = Mock(return_value=httpx.Response(200, json={"choices": [{"message": {"content": "好"}}]}))
    monkeypatch.setattr(settings.httpx, "post", post)
    response = admin.post(URL + "/test-ai", headers=ACCOUNT, json={"model": "other", "text": "private"})
    assert response.status_code == 204 and not response.content
    assert post.call_args.args == ("https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",)
    options = post.call_args.kwargs
    assert options["headers"] == {"Authorization": "Bearer " + KEY}
    assert not options["follow_redirects"] and not options["trust_env"]
    assert options["json"] == {"model": "qwen-flash", "max_tokens": 1, "enable_thinking": False,
                               "messages": [{"role": "user", "content": "回复好"}]}
    for invalid in (httpx.Response(401, text=KEY), httpx.Response(200, json={"choices": []})):
        post.return_value = invalid
        response = admin.post(URL + "/test-ai", headers=ACCOUNT)
        assert response.status_code == 502 and KEY not in response.text
