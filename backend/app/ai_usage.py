"""Per-account generation counters and lifetime limits shared with the admin console."""

from contextlib import closing
import sqlite3

from fastapi import HTTPException

from app.database import connect


def ensure_tables(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS ai_usage (
            owner_id TEXT PRIMARY KEY REFERENCES auth_users(id) ON DELETE CASCADE,
            calls INTEGER NOT NULL DEFAULT 0,
            metered_calls INTEGER NOT NULL DEFAULT 0,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS ai_limits (
            owner_id TEXT PRIMARY KEY REFERENCES auth_users(id) ON DELETE CASCADE,
            call_limit INTEGER NOT NULL CHECK(call_limit >= 0)
        )"""
    )


def set_limit(db: sqlite3.Connection, owner_id: str, limit: int | None) -> None:
    if limit is None:
        db.execute("DELETE FROM ai_limits WHERE owner_id = ?", (owner_id,))
    else:
        db.execute(
            "INSERT INTO ai_limits (owner_id, call_limit) VALUES (?, ?) "
            "ON CONFLICT(owner_id) DO UPDATE SET call_limit = excluded.call_limit",
            (owner_id, limit),
        )


def _account(db: sqlite3.Connection, owner_id: str) -> sqlite3.Row:
    row = db.execute(
        """SELECT l.call_limit, coalesce(a.calls, 0) AS calls, coalesce(a.metered_calls, 0) AS metered_calls,
                  coalesce(a.prompt_tokens, 0) AS prompt_tokens, coalesce(a.completion_tokens, 0) AS completion_tokens,
                  coalesce(a.total_tokens, 0) AS total_tokens
           FROM auth_users u
           LEFT JOIN ai_usage a ON a.owner_id = u.id
           LEFT JOIN ai_limits l ON l.owner_id = u.id
           WHERE u.id = ? AND u.is_active = 1""",
        (owner_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=401, detail="请重新登录。")
    return row


def for_account(owner_id: str) -> dict:
    with closing(connect()) as db, db:
        ensure_tables(db)
        return dict(_account(db, owner_id))


def start_call(owner_id: str) -> None:
    # Serialize the check with changes to limits and calls from other tabs.
    # Commit before contacting the provider, never holding the lock during a stream.
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        start_call_in(db, owner_id)


def start_call_in(db: sqlite3.Connection, owner_id: str) -> None:
    """Reserve one quota slot within the caller's write transaction."""
    ensure_tables(db)
    row = _account(db, owner_id)
    if row["call_limit"] is not None and row["calls"] >= row["call_limit"]:
        raise HTTPException(status_code=429, detail="已达到账号的 AI 累计调用上限。")
    db.execute(
        "INSERT INTO ai_usage (owner_id, calls) VALUES (?, 1) "
        "ON CONFLICT(owner_id) DO UPDATE SET calls = calls + 1", (owner_id,)
    )


def record_tokens(owner_id: str, usage: dict[str, int], *, complete: bool = True) -> None:
    with closing(connect()) as db, db:
        record_tokens_in(db, owner_id, usage, complete=complete)


def record_tokens_in(db: sqlite3.Connection, owner_id: str, usage: dict[str, int], *, complete: bool) -> None:
    db.execute(
        """UPDATE ai_usage SET metered_calls = metered_calls + ?,
            prompt_tokens = prompt_tokens + ?, completion_tokens = completion_tokens + ?,
            total_tokens = total_tokens + ? WHERE owner_id = ?""",
        (int(complete), usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"], owner_id),
    )
