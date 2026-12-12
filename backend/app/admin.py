"""Manage local accounts without exposing their stored content or credentials."""

from contextlib import closing
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app import admin_log
from app.auth import _open_db, require_admin
from app.local_access import require_local_request

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_local_request)])


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    is_active: bool
    ai_call_limit: int | None = Field(ge=0, le=1_000_000_000)


def ensure_limits(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS ai_limits (
            owner_id TEXT PRIMARY KEY REFERENCES auth_users(id) ON DELETE CASCADE,
            call_limit INTEGER NOT NULL CHECK(call_limit >= 0)
        )"""
    )


@router.get("/overview")
def overview(response: Response, _: str = Depends(require_admin)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    with closing(_open_db()) as db, db:
        db.execute("BEGIN")
        ensure_limits(db)
        # Content tables are created on first use. Do not trigger legacy data migrations here.
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        usage = {}
        if "ai_usage" in tables:
            usage = {
                row["owner_id"]: (row["calls"], row["total_tokens"])
                for row in db.execute("SELECT owner_id, calls, total_tokens FROM ai_usage")
            }
        users = []
        for row in db.execute(
            """SELECT u.id, u.email, u.created_at, u.is_admin, u.is_active, l.call_limit
               FROM auth_users u LEFT JOIN ai_limits l ON l.owner_id = u.id
               ORDER BY u.is_admin DESC, u.created_at DESC, u.email"""
        ):
            calls, tokens = usage.get(row["id"], (0, 0))
            users.append({
                "id": row["id"], "email": row["email"], "created_at": row["created_at"],
                "is_admin": bool(row["is_admin"]), "is_active": bool(row["is_active"]),
                "ai_call_limit": row["call_limit"], "calls": calls, "total_tokens": tokens,
            })
        return {
            "users": users,
            "note_count": db.execute("SELECT count(*) FROM notes").fetchone()[0] if "notes" in tables else 0,
            "file_count": db.execute("SELECT count(*) FROM files").fetchone()[0] if "files" in tables else 0,
            "events": admin_log.recent(db),
        }


@router.patch("/users/{user_id}", status_code=204)
def update_user(user_id: str, payload: UserUpdate, actor_id: str = Depends(require_admin)) -> None:
    with closing(_open_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        user = db.execute("SELECT is_admin FROM auth_users WHERE id = ?", (user_id,)).fetchone()
        if user is None:
            raise HTTPException(status_code=404, detail="账号不存在。")
        if user["is_admin"] and not payload.is_active:
            raise HTTPException(status_code=409, detail="不能禁用管理员。")
        db.execute("UPDATE auth_users SET is_active = ? WHERE id = ?", (payload.is_active, user_id))
        if not payload.is_active:
            db.execute("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))
        ensure_limits(db)
        if payload.ai_call_limit is None:
            db.execute("DELETE FROM ai_limits WHERE owner_id = ?", (user_id,))
        else:
            db.execute(
                "INSERT INTO ai_limits (owner_id, call_limit) VALUES (?, ?) "
                "ON CONFLICT(owner_id) DO UPDATE SET call_limit = excluded.call_limit",
                (user_id, payload.ai_call_limit),
            )
        admin_log.record(db, actor_id, "user_updated", user_id)
