"""Manage local accounts without exposing their stored content or credentials."""

from contextlib import closing

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app import admin_log, ai_usage
from app.auth import _open_db, require_admin
from app.local_access import require_local_request

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_local_request)])


class UserPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    is_active: bool
    ai_call_limit: int | None = Field(ge=0, le=1_000_000_000)


class UserUpdate(UserPolicy):
    expected: UserPolicy


@router.get("/overview")
def overview(response: Response, _: str = Depends(require_admin)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    with closing(_open_db()) as db, db:
        ai_usage.ensure_tables(db)
        db.execute("BEGIN")
        # Content tables are created on first use. Do not trigger legacy data migrations here.
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        users = []
        for row in db.execute(
            """SELECT u.id, u.email, u.created_at, u.is_admin, u.is_active, l.call_limit,
                      coalesce(a.calls, 0) AS calls, coalesce(a.total_tokens, 0) AS total_tokens
               FROM auth_users u
               LEFT JOIN ai_limits l ON l.owner_id = u.id
               LEFT JOIN ai_usage a ON a.owner_id = u.id
               ORDER BY u.is_admin DESC, u.created_at DESC, u.email"""
        ):
            users.append({
                "id": row["id"], "email": row["email"], "created_at": row["created_at"],
                "is_admin": bool(row["is_admin"]), "is_active": bool(row["is_active"]),
                "ai_call_limit": row["call_limit"], "calls": row["calls"], "total_tokens": row["total_tokens"],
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
        ai_usage.ensure_tables(db)
        user = db.execute(
            """SELECT u.is_admin, u.is_active, l.call_limit
               FROM auth_users u LEFT JOIN ai_limits l ON l.owner_id = u.id WHERE u.id = ?""",
            (user_id,),
        ).fetchone()
        if user is None:
            raise HTTPException(status_code=404, detail="账号不存在。")
        if (bool(user["is_active"]), user["call_limit"]) != (payload.expected.is_active, payload.expected.ai_call_limit):
            raise HTTPException(status_code=409, detail="账号设置已变更，请刷新后重试。")
        if user["is_admin"] and not payload.is_active:
            raise HTTPException(status_code=409, detail="不能禁用管理员。")
        db.execute("UPDATE auth_users SET is_active = ? WHERE id = ?", (payload.is_active, user_id))
        if not payload.is_active:
            db.execute("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))
        ai_usage.set_limit(db, user_id, payload.ai_call_limit)
        admin_log.record(db, actor_id, "user_updated", user_id)
