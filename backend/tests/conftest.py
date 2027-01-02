"""Shared API clients backed by real login sessions in an isolated database."""

from contextlib import ExitStack

from fastapi.testclient import TestClient
import pytest

from app import auth
from app.main import app


@pytest.fixture(autouse=True)
def isolated_database(monkeypatch, tmp_path):
    # The worker checks for interrupted jobs at startup, including during health checks.
    monkeypatch.setenv("INSPIRATION_NOTES_DB_PATH", str(tmp_path / "api.sqlite3"))
    # The default suite must behave identically with and without local model weights.
    monkeypatch.setenv("INSPIRATION_KNOWLEDGE_MODEL", "off")


@pytest.fixture
def clients(monkeypatch, tmp_path):
    monkeypatch.setenv("INSPIRATION_AUTH_SECRET", "api-test-secret")
    sent = {}
    monkeypatch.setattr(auth, "_send_code", lambda email, code: sent.__setitem__(email, code))
    with ExitStack() as stack:
        alice = stack.enter_context(TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50001)))
        bob = stack.enter_context(TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50002)))
        guest = stack.enter_context(TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50003)))
        for client, email in [(alice, "alice@example.com"), (bob, "bob@example.com")]:
            assert client.post("/api/auth/request-code", json={"email": email}).status_code == 204
            registration = {"email": email, "code": sent[email], "password": "test-password"}
            assert client.post("/api/auth/register", json=registration).status_code == 200
        yield alice, bob, guest
