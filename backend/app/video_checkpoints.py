"""Durable checkpoints for one account's video job, never for audio files or credentials."""

import asyncio
from contextlib import closing
import json
import sqlite3
from time import time

from cryptography.fernet import InvalidToken
from fastapi import HTTPException

from app import ai_usage, settings, tasks
from app.database import connect


def write(db: sqlite3.Connection, owner: str, task: str, stage: str, value: str, part: int = 0) -> None:
    # Authenticate the owner, task and position along with the contents, including when rows are swapped.
    first = stage == "request" and db.execute("SELECT 1 FROM video_checkpoints LIMIT 1").fetchone() is None
    cipher = settings.local_cipher(db, suffix=".jobs.key", create=first)
    data = json.dumps([owner, task, stage, part, value], ensure_ascii=False).encode()
    db.execute(
        "INSERT INTO video_checkpoints(task_id, stage, part, ciphertext) VALUES(?,?,?,?) "
        "ON CONFLICT(task_id,stage,part) DO UPDATE SET ciphertext=excluded.ciphertext",
        (task, stage, part, cipher.encrypt(data)),
    )


def read(db: sqlite3.Connection, owner: str, task: str) -> dict[str, dict[int, str]]:
    rows = db.execute(
        "SELECT stage, part, ciphertext FROM video_checkpoints JOIN tasks ON id=task_id "
        "WHERE task_id=? AND owner_id=?", (task, owner),
    ).fetchall()
    if not rows:
        raise HTTPException(409, "Source unavailable")
    cipher = settings.local_cipher(db, suffix=".jobs.key")
    parts: dict[str, dict[int, str]] = {}
    try:
        for row in rows:
            stage, index = row["stage"], row["part"]
            data = json.loads(cipher.decrypt(row["ciphertext"]))
            if data[:4] != [owner, task, stage, index] or len(data) != 5 or not isinstance(data[4], str):
                raise ValueError
            parts.setdefault(stage, {})[index] = data[4]
    except (InvalidToken, ValueError, TypeError, KeyError, RecursionError):
        raise HTTPException(409, "Source unavailable") from None
    return parts


def tick(db: sqlite3.Connection, task: str, *, running: bool) -> None:
    # Store elapsed time at progress boundaries. Do not count time spent waiting to resume.
    now = time()
    db.execute(
        """UPDATE video_progress SET elapsed=elapsed+max(0, ?-coalesce(running_since, ?)),
           running_since=? WHERE task_id=?""", (now, now, now if running else None, task),
    )


def _require_active(db: sqlite3.Connection, owner: str, task: str) -> None:
    if not db.execute(
        "SELECT 1 FROM tasks WHERE id=? AND owner_id=? AND status IN (?,?,?)", (task, owner, *tasks.ACTIVE),
    ).fetchone():
        raise asyncio.CancelledError


def charge(owner: str, task: str) -> None:
    # A crash between billing the caller and emitting the first request must not consume a second slot.
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _require_active(db, owner, task)
        if db.execute("UPDATE video_progress SET charged=1 WHERE task_id=? AND charged=0", (task,)).rowcount:
            ai_usage.start_call_in(db, owner)


def store(owner: str, task: str, stage: str, value: str, part: int = 0) -> None:
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _require_active(db, owner, task)
        write(db, owner, task, stage, value, part)
        if stage == "asr":
            db.execute("UPDATE video_progress SET completed_asr=max(completed_asr,?) WHERE task_id=?", (part, task))
        elif stage == "chapter":
            db.execute("UPDATE video_progress SET completed_chapters=max(completed_chapters,?) WHERE task_id=?", (part, task))
        tick(db, task, running=True)


def collect(owner: str, task: str, usage: dict[str, int] | None) -> None:
    # Commit each returned usage once. Replaying a checkpoint never comes through this path.
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _require_active(db, owner, task)
        if usage is None:
            db.execute("UPDATE video_progress SET usage_incomplete=1 WHERE task_id=?", (task,))
        else:
            ai_usage.record_tokens_in(db, owner, usage, complete=False)
            db.execute("UPDATE video_progress SET total_tokens=total_tokens+? WHERE task_id=?", (usage["total_tokens"], task))


def finish(db: sqlite3.Connection, owner: str, task: str) -> None:
    # The note, its original, the final metering flag and cleanup commit together.
    tick(db, task, running=False)
    if db.execute(
        "SELECT 1 FROM video_progress WHERE task_id=? AND charged=1 AND usage_incomplete=0", (task,),
    ).fetchone():
        db.execute("UPDATE ai_usage SET metered_calls=metered_calls+1 WHERE owner_id=?", (owner,))
    db.execute("DELETE FROM video_checkpoints WHERE task_id=?", (task,))
