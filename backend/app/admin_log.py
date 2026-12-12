"""Store identifiers and operation names only, never configuration or note content."""

import sqlite3
import time


def _ensure_table(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS admin_events (
            id INTEGER PRIMARY KEY,
            actor_id TEXT NOT NULL REFERENCES auth_users(id),
            action TEXT NOT NULL,
            target_id TEXT REFERENCES auth_users(id),
            created_at INTEGER NOT NULL
        )"""
    )


def record(db: sqlite3.Connection, actor_id: str, action: str, target_id: str | None = None) -> None:
    _ensure_table(db)
    db.execute(
        "INSERT INTO admin_events (actor_id, action, target_id, created_at) VALUES (?, ?, ?, ?)",
        (actor_id, action, target_id, int(time.time())),
    )


def recent(db: sqlite3.Connection) -> list[dict]:
    _ensure_table(db)
    rows = db.execute(
        """SELECT actor.email AS actor, e.action, target.email AS target, e.created_at
           FROM admin_events e
           JOIN auth_users actor ON actor.id = e.actor_id
           LEFT JOIN auth_users target ON target.id = e.target_id
           ORDER BY e.id DESC LIMIT 50"""
    )
    return [dict(row) for row in rows]
