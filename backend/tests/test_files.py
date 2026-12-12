"""Account-scoped transcript storage with byte-preserving downloads."""

import asyncio
from contextlib import closing
from urllib.parse import quote

from fastapi import HTTPException, Request
import pytest

from app import timestamps
from app.database import connect
from app.files import MAX_BYTES, _read_upload

URL = "/api/files"
NAME = "课程 1 + 100% 的 '字幕'.SRT"
BODY = "\ufeff1\r\n00:00:01,000 --> 00:00:02,000\r\n字幕\t内容\r\n".encode()
HEADERS = {"Content-Type": "application/octet-stream", "X-File-Name": quote(NAME, safe="!'()*")}


def test_file_lifecycle_original_bytes_and_duplicate_names(clients):
    alice, _, _ = clients
    assert alice.get(URL).json() == []
    response = alice.post(URL, headers={**HEADERS, "X-Expected-Account": "alice@example.com"}, content=BODY)
    assert response.status_code == 201
    first = response.json()
    assert set(first) == {"id", "name", "size", "created_at", "updated_at"}
    assert first["name"] == NAME
    assert first["size"] == len(BODY)
    assert first["created_at"] == first["updated_at"]
    item = f"{URL}/{first['id']}"
    second = alice.post(URL, headers=HEADERS, content=b"another").json()
    assert second["id"] != first["id"]
    listing = alice.get(URL)
    assert listing.headers["cache-control"] == "no-store"
    assert listing.json() == [second, first]
    download = alice.get(item)
    assert download.content == BODY
    assert download.headers["content-type"] == "application/octet-stream"
    assert download.headers["content-disposition"] == f"attachment; filename*=UTF-8''{quote(NAME)}"
    assert download.headers["x-content-type-options"] == "nosniff"
    assert download.headers["cache-control"] == "no-store"

    renamed = alice.patch(item, json={"name": "新名字.srt", "expected_updated_at": first["updated_at"]})
    assert renamed.status_code == 200
    modified = renamed.json()
    assert modified["updated_at"] > first["updated_at"]
    assert modified == {**first, "name": "新名字.srt", "updated_at": modified["updated_at"]}
    assert alice.get(URL).json() == [modified, second]
    assert alice.get(item).content == BODY
    version = {"expected_updated_at": modified["updated_at"]}
    assert alice.delete(item, params=version).status_code == 204
    assert alice.delete(item, params=version).status_code == 404
    assert alice.get(item).status_code == 404
    assert alice.get(URL).json() == [second]


def test_isolation_local_access_and_expired_sessions(clients):
    alice, bob, guest = clients
    file = alice.post(URL, headers=HEADERS, content=BODY).json()
    item = f"{URL}/{file['id']}"
    version = {"expected_updated_at": file["updated_at"]}
    edit = {"name": "new.srt", **version}
    assert bob.get(URL).json() == []
    assert bob.get(item).status_code == 404
    assert bob.patch(item, json=edit).status_code == 404
    assert bob.delete(item, params=version).status_code == 404
    for client, headers, expected in (
        (guest, {}, 401),
        (alice, {"Origin": "https://attacker.example"}, 403),
        (alice, {"X-Expected-Account": "bob@example.com"}, 409),
    ):
        assert client.get(URL, headers=headers).status_code == expected
        assert client.post(URL, headers={**HEADERS, **headers}, content=BODY).status_code == expected
        assert client.get(item, headers=headers).status_code == expected
        assert client.patch(item, headers=headers, json=edit).status_code == expected
        assert client.delete(item, headers=headers, params=version).status_code == expected
    assert alice.get(URL).json() == [file]
    with closing(connect()) as db, db:
        db.execute("UPDATE auth_sessions SET expires_at = 0")
    assert alice.get(item).status_code == 401
    assert alice.post(URL, headers=HEADERS, content=BODY).status_code == 401


def test_invalid_names_and_stale_versions(clients, monkeypatch):
    alice, _, _ = clients
    file = alice.post(URL, headers=HEADERS, content=BODY).json()
    item = f"{URL}/{file['id']}"
    version = {"expected_updated_at": file["updated_at"]}
    for name in (
        ".srt", "...srt", "　.srt", "a", "a.exe", "a.srt ", "../a.srt", "a\\b.srt", "x:s.srt",
        'a".srt', "a?.srt", "a\r\nb.srt", "a\x00.srt", "a\u202e.srt", "CON.srt", "a" * 177 + ".srt",
    ):
        headers = {**HEADERS, "X-File-Name": quote(name, safe="")}
        assert alice.post(URL, headers=headers, content=BODY).status_code == 422
        assert alice.patch(item, json={"name": name, **version}).status_code == 422
    for encoded in ("a%.txt", "a%GG.txt", "a%ff.txt", "%E4%B8.txt", "a b.txt", "a+b.txt"):
        headers = {**HEADERS, "X-File-Name": encoded}
        assert alice.post(URL, headers=headers, content=BODY).status_code == 422
    assert alice.post(URL, headers={"Content-Type": "application/octet-stream"}, content=BODY).status_code == 422
    assert alice.patch(item, json={"name": "other.txt", **version}).status_code == 422
    assert alice.patch(item, json={"name": "other.srt"}).status_code == 422
    assert alice.delete(item).status_code == 422
    assert alice.get(URL).json() == [file]

    monkeypatch.setattr(timestamps, "now", lambda: file["updated_at"])
    edited = alice.patch(item, json={"name": "a.srt", **version}).json()
    assert edited["updated_at"] > file["updated_at"]
    assert alice.patch(item, json={"name": "b.srt", **version}).status_code == 409
    assert alice.delete(item, params=version).status_code == 409
    assert alice.get(URL).json() == [edited]


def test_content_validation_and_byte_limit(clients):
    alice, _, _ = clients
    headers = {**HEADERS, "X-File-Name": "notes.txt"}
    assert alice.post(URL, headers={**headers, "Content-Type": "text/plain"}, content=BODY).status_code == 415
    for invalid in (b"", b"\xef\xbb\xbf \r\n", b"\xff", b"x\x00", b"x\x1b", b"x\x7f", b"\xc2\x80"):
        assert alice.post(URL, headers=headers, content=invalid).status_code == 422
    body = b"x" * MAX_BYTES
    assert alice.post(URL, headers=headers, content=body + b"x").status_code == 413
    assert alice.get(URL).json() == []
    boundary = {**headers, "X-File-Name": quote("🎬" * 176 + ".VTT")}
    created = alice.post(URL, headers=boundary, content=body)
    assert created.status_code == 201
    assert created.json()["size"] == MAX_BYTES


def test_stream_limit_stops_reading_before_end_of_request():
    chunks = iter([b"x" * MAX_BYTES, b"x"])

    async def receive():
        return {"type": "http.request", "body": next(chunks), "more_body": True}

    request = Request({"type": "http", "headers": [(b"content-type", b"application/octet-stream")]}, receive)
    with pytest.raises(HTTPException) as error:
        asyncio.run(_read_upload(request))
    assert error.value.status_code == 413
