"""Email-code sign-in for the local development application."""

from contextlib import closing
from email.message import EmailMessage
import hashlib
import hmac
import os
import re
import secrets
import smtplib
import ssl
import time
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, field_validator

from app.database import connect
from app.local_access import require_local_request

router = APIRouter(prefix="/api/auth", tags=["auth"], dependencies=[Depends(require_local_request)])

_PROCESS_CODE_SECRET = secrets.token_bytes(32)
_CODE_TTL = 600
_SEND_COOLDOWN = 60
_SEND_WINDOW = 3600
_SEND_LIMIT = 20
_VERIFY_WINDOW = 600
_VERIFY_LIMIT = 60
_MAX_ATTEMPTS = 5
_SESSION_TTL = 7 * 24 * 60 * 60
_COOKIE = "inspiration_session"


def _open_db():
    connection = connect()
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS auth_users (
            id TEXT PRIMARY KEY,
            email TEXT NOT NULL UNIQUE,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS auth_codes (
            email TEXT PRIMARY KEY,
            code_digest TEXT NOT NULL,
            expires_at INTEGER NOT NULL,
            last_sent INTEGER NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS auth_email_sends (
            email TEXT PRIMARY KEY,
            last_sent INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS auth_sessions (
            token_digest TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
            expires_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS auth_events (
            kind TEXT NOT NULL,
            client_ip TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS auth_events_window ON auth_events(kind, client_ip, created_at);
        """
    )
    return connection


class EmailInput(BaseModel):
    email: str = Field(strict=True, min_length=3, max_length=254)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        value = value.strip().lower()
        local, separator, domain = value.rpartition("@")
        if (
            not separator or len(local) > 64 or len(domain) > 253
            or not re.fullmatch(r"[a-z0-9!#$%&'*+/=?^_`{|}~.-]+", local)
            or local.startswith(".") or local.endswith(".") or ".." in local
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in domain.split("."))
            or "." not in domain
        ):
            raise ValueError("Invalid email address")
        return value


class VerifyInput(EmailInput):
    code: str = Field(strict=True, pattern=r"^[0-9]{6}$")


def _code_digest(email: str, code: str) -> str:
    # A configured secret is stable across processes; without it, codes expire
    # on restart. Never store the plaintext code or an unkeyed six-digit hash.
    configured = os.environ.get("INSPIRATION_AUTH_SECRET")
    secret = configured.encode("utf-8") if configured else _PROCESS_CODE_SECRET
    return hmac.new(secret, f"{email}:{code}".encode("utf-8"), hashlib.sha256).hexdigest()


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _send_code(email: str, code: str) -> None:
    backend = os.environ.get("INSPIRATION_MAIL_BACKEND", "").strip().lower()
    if backend == "console":
        # This mode must be explicitly selected and all routes remain local-only.
        print(f"[本地开发邮件] 验证码已发送至 {email}: {code}", flush=True)
        return
    if backend != "smtp":
        raise RuntimeError("Email delivery is not configured")
    host = os.environ.get("INSPIRATION_SMTP_HOST", "").strip()
    sender = os.environ.get("INSPIRATION_SMTP_FROM", "").strip()
    username = os.environ.get("INSPIRATION_SMTP_USERNAME", "")
    password = os.environ.get("INSPIRATION_SMTP_PASSWORD", "")
    security = os.environ.get("INSPIRATION_SMTP_SECURITY", "starttls").strip().lower()
    if not host or not sender or security not in {"ssl", "starttls"} or bool(username) != bool(password):
        raise RuntimeError("SMTP is not configured")
    port = int(os.environ.get("INSPIRATION_SMTP_PORT", "465" if security == "ssl" else "587"))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid SMTP port")
    mail = EmailMessage()
    mail["From"] = sender
    mail["To"] = email
    mail["Subject"] = "灵感笔记登录验证码"
    mail.set_content(f"你的灵感笔记登录验证码是 {code}，10 分钟内有效。请勿向他人透露。")
    context = ssl.create_default_context()
    if security == "ssl":
        smtp = smtplib.SMTP_SSL(host, port, timeout=10, context=context)
    else:
        smtp = smtplib.SMTP(host, port, timeout=10)
    with smtp:
        if security == "starttls":
            smtp.starttls(context=context)
        if username:
            smtp.login(username, password)
        smtp.send_message(mail)


@router.post("/request-code", status_code=status.HTTP_204_NO_CONTENT)
def request_code(payload: EmailInput, request: Request) -> Response:
    now = int(time.time())
    ip = request.client.host if request.client else "unknown"
    with closing(_open_db()) as db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT last_sent FROM auth_email_sends WHERE email = ?", (payload.email,)).fetchone()
        count = db.execute(
            "SELECT count(*) FROM auth_events WHERE kind='send' AND client_ip=? AND created_at>?",
            (ip, now - _SEND_WINDOW),
        ).fetchone()[0]
        if (old and old["last_sent"] > now - _SEND_COOLDOWN) or count >= _SEND_LIMIT:
            db.rollback()
            raise HTTPException(status_code=429, detail="Too many requests; try later")
        code = f"{secrets.randbelow(1_000_000):06d}"
        digest = _code_digest(payload.email, code)
        db.execute(
            "INSERT INTO auth_codes(email,code_digest,expires_at,last_sent,attempts) VALUES (?,?,?,?,0) "
            "ON CONFLICT(email) DO UPDATE SET code_digest=excluded.code_digest,expires_at=excluded.expires_at,"
            "last_sent=excluded.last_sent,attempts=0",
            (payload.email, digest, now + _CODE_TTL, now),
        )
        db.execute(
            "INSERT INTO auth_email_sends(email,last_sent) VALUES (?,?) "
            "ON CONFLICT(email) DO UPDATE SET last_sent=excluded.last_sent",
            (payload.email, now),
        )
        db.execute("DELETE FROM auth_email_sends WHERE last_sent < ?", (now - _SEND_WINDOW,))
        db.execute("DELETE FROM auth_events WHERE created_at < ?", (now - _SEND_WINDOW,))
        db.execute("INSERT INTO auth_events VALUES('send',?,?)", (ip, now))
        db.commit()
    try:
        _send_code(payload.email, code)
    except Exception:
        # Do not expose provider errors or credentials. Remove only this code;
        # a newer concurrent request must never be invalidated.
        with closing(_open_db()) as db, db:
            db.execute("DELETE FROM auth_codes WHERE email=? AND code_digest=?", (payload.email, digest))
        raise HTTPException(status_code=503, detail="Email delivery unavailable") from None
    return Response(status_code=204)


@router.post("/verify-code")
def verify_code(payload: VerifyInput, request: Request, response: Response) -> dict[str, str]:
    now = int(time.time())
    ip = request.client.host if request.client else "unknown"
    error = None
    user_id = None
    token = None
    with closing(_open_db()) as db:
        db.execute("BEGIN IMMEDIATE")
        count = db.execute(
            "SELECT count(*) FROM auth_events WHERE kind='verify' AND client_ip=? AND created_at>?",
            (ip, now - _VERIFY_WINDOW),
        ).fetchone()[0]
        if count >= _VERIFY_LIMIT:
            db.rollback()
            raise HTTPException(status_code=429, detail="Too many attempts; try later")
        db.execute("INSERT INTO auth_events VALUES('verify',?,?)", (ip, now))
        row = db.execute("SELECT * FROM auth_codes WHERE email=?", (payload.email,)).fetchone()
        if not row or row["expires_at"] <= now or row["attempts"] >= _MAX_ATTEMPTS:
            error = True
        elif not hmac.compare_digest(row["code_digest"], _code_digest(payload.email, payload.code)):
            db.execute("UPDATE auth_codes SET attempts=attempts+1 WHERE email=?", (payload.email,))
            error = True
        else:
            db.execute("DELETE FROM auth_codes WHERE email=?", (payload.email,))
            db.execute(
                "INSERT OR IGNORE INTO auth_users(id,email,created_at) VALUES(?,?,?)",
                (str(uuid4()), payload.email, now),
            )
            user_id = db.execute("SELECT id FROM auth_users WHERE email=?", (payload.email,)).fetchone()[0]
            token = secrets.token_urlsafe(32)
            db.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (now,))
            db.execute("INSERT INTO auth_sessions VALUES(?,?,?)", (_token_digest(token), user_id, now + _SESSION_TTL))
        db.commit()
    if error:
        raise HTTPException(status_code=400, detail="Invalid or expired verification code")
    response.set_cookie(
        _COOKIE, token, max_age=_SESSION_TTL, httponly=True,
        secure=request.url.scheme == "https" or os.environ.get("INSPIRATION_COOKIE_SECURE", "").lower() == "true",
        samesite="strict", path="/",
    )
    return {"email": payload.email}


def require_user(request: Request) -> str:
    token = request.cookies.get(_COOKIE, "")
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise HTTPException(status_code=401, detail="Authentication required")
    with closing(_open_db()) as db:
        row = db.execute(
            "SELECT auth_sessions.user_id, auth_users.email FROM auth_sessions "
            "JOIN auth_users ON auth_users.id=auth_sessions.user_id "
            "WHERE token_digest=? AND expires_at>?",
            (_token_digest(token), int(time.time())),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    expected_account = request.headers.get("X-Expected-Account")
    if expected_account is not None and expected_account.strip().lower() != row["email"]:
        raise HTTPException(status_code=409, detail="Account changed")
    return row["user_id"]


@router.get("/me")
def current_user(user_id: str = Depends(require_user)) -> dict[str, str]:
    with closing(_open_db()) as db:
        row = db.execute("SELECT email FROM auth_users WHERE id=?", (user_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return {"email": row["email"]}


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request) -> Response:
    token = request.cookies.get(_COOKIE, "")
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        if request.headers.get("X-Expected-Account") is not None:
            try:
                require_user(request)
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
        with closing(_open_db()) as db, db:
            db.execute("DELETE FROM auth_sessions WHERE token_digest=?", (_token_digest(token),))
    response = Response(status_code=204)
    response.delete_cookie(_COOKIE, path="/", httponly=True, samesite="strict")
    return response
