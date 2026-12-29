"""Immutable snapshots of public videos generated with the system presets.

Never read notes or user-edited sources to serve another account. Only the
generation transaction can publish a result, before any user can edit it.
"""

import asyncio
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from hashlib import sha256
import json
import sqlite3
from threading import Lock

from app import bilibili, note_sources, platforms
from app.database import connect
from app.video_preferences import WritingStyle
from app.video_selection import Selection

HIT = "已复用系统缓存，笔记已保存"
# The same transcript remains reusable after a change to the writing or layout rules.
_FORMAT_VERSION = 2
_pending: set[str] = set()
_lock = Lock()


def preset_key(
    template_id: str, name: str, template: str, detail: str = "standard", prompt_version: int = 1,
    style: WritingStyle | None = None,
) -> str | None:
    if template_id not in ("course", "detailed", "brief", "tutorial", "technical", "interview", "meeting", "reading"):
        return None
    # Include the exact prompt and name. Clients control these fields, so a
    # modified prompt can never supply a cached answer for a different one.
    # Keep the previous standard preset addressable through the classic prompt.
    options = [] if (prompt_version, detail) == (1, "standard") else [prompt_version, detail]
    if prompt_version == 3:
        options.append((style or WritingStyle()).model_dump())
    # Leave V1/V2 addresses unchanged so old cache-only jobs still resume for free.
    layout = 3 if prompt_version == 3 else _FORMAT_VERSION
    return sha256(json.dumps([layout, template_id, name, template, *options], sort_keys=True).encode()).hexdigest()


def _key(url: str) -> str:
    url = platforms.validate_url(url)
    # A short link might itself redirect to P2. An explicit ?p=1 overrides it.
    return url if url.startswith("https://b23.tv/") else url.removesuffix("?p=1")


def _ensure(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS system_video_sources (
            url TEXT PRIMARY KEY, source TEXT NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS system_video_aliases (
            alias TEXT PRIMARY KEY, url TEXT NOT NULL REFERENCES system_video_sources(url) ON DELETE CASCADE
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS system_video_results (
            url TEXT NOT NULL REFERENCES system_video_sources(url) ON DELETE CASCADE,
            preset TEXT NOT NULL, model TEXT NOT NULL, markdown TEXT NOT NULL,
            PRIMARY KEY (url, preset)
        )"""
    )


@dataclass(repr=False)
class Snapshot:
    source: note_sources.Source
    model: str | None
    markdown: str | None


def lookup(url: str, preset: str, variant: str = "") -> Snapshot | None:
    key = _key(url) + variant
    with closing(connect()) as db:
        _ensure(db)
        row = db.execute(
            """SELECT s.source, r.model, r.markdown FROM system_video_sources s
               LEFT JOIN system_video_results r ON r.url=s.url AND r.preset=?
               WHERE s.url=coalesce((SELECT url FROM system_video_aliases WHERE alias=?), ?)""",
            (preset, key, key),
        ).fetchone()
    if not row:
        return None
    source = note_sources.Source.model_validate_json(row["source"])
    return Snapshot(source, row["model"], row["markdown"])


def matching(url: str, preset: str, options: Selection) -> Snapshot | None:
    exact = lookup(url, preset, options.variant)
    if exact or not options.ranges:
        return exact
    # Only the original public transcript may be sliced. Never return the full note
    # or treat a partial transcript as the source for a different selection.
    whole = lookup(url, preset, options.model_copy(update={"ranges": ()}).variant)
    if not whole or options.ranges[-1][1] > whole.source.duration:
        return None
    try:
        text = bilibili.slice_transcript(whole.source.transcript, options.ranges)
    except bilibili.VideoError:
        return None
    if not text.strip():
        return None
    return Snapshot(whole.source.model_copy(update={"transcript": text, "selection": options.selection}), None, None)


def remember_alias(db: sqlite3.Connection, submitted_url: str, canonical: str, variant: str = "") -> None:
    url = _key(canonical) + variant
    alias = _key(submitted_url) + variant
    if alias != url and not alias.startswith("https://www.bilibili.com/video/BV"):
        db.execute("INSERT OR IGNORE INTO system_video_aliases VALUES (?, ?)", (alias, url))


def publish(db: sqlite3.Connection, source: note_sources.Source, preset: str, model: str, markdown: str,
            variant: str = "") -> None:
    _ensure(db)
    url = _key(source.url) + variant
    if source.version or source.kind == "legacy" or (source.kind == "asr" and not source.precise):
        raise ValueError("Expected a public, unmodified transcript")
    db.execute("INSERT OR IGNORE INTO system_video_sources VALUES (?, ?)", (url, source.model_dump_json()))
    db.execute("INSERT OR IGNORE INTO system_video_results VALUES (?, ?, ?, ?)", (url, preset, model, markdown))


@asynccontextmanager
async def serialize(url: str):
    """One worker per video in this single-process app. Waiters recheck the cache."""
    key = _key(url)
    while True:
        with _lock:
            if key not in _pending:
                _pending.add(key)
                break
        await asyncio.sleep(0.1)
    try:
        yield
    finally:
        with _lock:
            _pending.remove(key)
