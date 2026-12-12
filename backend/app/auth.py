"""Password sessions, verified registration and local administrator setup."""

from contextlib import closing
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.auth_credentials import consume_setup_token, hash_password, setup_token, verify_password
from app.database import connect
from app.local_access import require_local_request


class _AuthRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                result = await handler(request)
            except RequestValidationError:
                # FastAPI's default validation errors may echo the password, token or code.
                raise HTTPException(status_code=422, detail="Invalid authentication input") from None
            result.headers["Cache-Control"] = "no-store"
            return result

        return handle


router = APIRouter(
    prefix="/api/auth", tags=["auth"], dependencies=[Depends(require_local_request)], route_class=_AuthRoute
)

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


def _open_db() -> sqlite3.Connection:
    db = connect()
    try:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS auth_users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                created_at INTEGER NOT NULL,
                password_hash TEXT,
                is_admin INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS auth_setup (
                id INTEGER PRIMARY KEY CHECK (id=1),
                token_digest BLOB NOT NULL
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
        additions = {
            "password_hash": "TEXT",
            "is_admin": "INTEGER NOT NULL DEFAULT 0",
            "is_active": "INTEGER NOT NULL DEFAULT 1",
        }
        if additions.keys() - {row["name"] for row in db.execute("PRAGMA table_info(auth_users)")}:
            with db:
                db.execute("BEGIN IMMEDIATE")
                # Recheck under the lock in case another request just migrated the database.
                columns = {row["name"] for row in db.execute("PRAGMA table_info(auth_users)")}
                for column, definition in additions.items():
                    if column not in columns:
                        db.execute(f"ALTER TABLE auth_users ADD COLUMN {column} {definition}")
    except Exception:
        db.close()
        raise
    return db


class EmailInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    email: str = Field(min_length=3, max_length=254)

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


class LoginInput(EmailInput):
    password: str = Field(min_length=8, max_length=128, repr=False)

    @field_validator("password")
    @classmethod
    def non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Blank password")
        return value


class RegisterInput(LoginInput):
    code: str = Field(pattern=r"^[0-9]{6}$", repr=False)


class SetupInput(LoginInput):
    token: str = Field(max_length=128, repr=False)


class Session(BaseModel):
    email: str
    is_admin: bool


def _code_digest(email: str, code: str) -> str:
    configured = os.environ.get("INSPIRATION_AUTH_SECRET")
    secret = configured.encode("utf-8") if configured else _PROCESS_CODE_SECRET
    return hmac.new(secret, f"{email}:{code}".encode("utf-8"), hashlib.sha256).hexdigest()


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _send_code(email: str, code: str) -> str:
    from app.settings import send_code

    return send_code(email, code)


def _registration_target(db: sqlite3.Connection, email: str) -> sqlite3.Row | None:
    from app.settings import registration_enabled

    user = db.execute("SELECT * FROM auth_users WHERE email=?", (email,)).fetchone()
    if user is not None:
        if not user["is_active"]:
            raise HTTPException(status_code=403, detail="Registration unavailable")
        if user["password_hash"] is not None:
            raise HTTPException(status_code=409, detail="Email already registered")
    elif not registration_enabled():
        raise HTTPException(status_code=403, detail="Registration unavailable")
    return user


def _attempt(db: sqlite3.Connection, request: Request, kind: str, now: int, *, email: str = "") -> None:
    """Called in a write transaction. Count attempts before doing expensive work."""
    ip = request.client.host
    window, limit = (_SEND_WINDOW, _SEND_LIMIT) if kind == "send" else (_VERIFY_WINDOW, _VERIFY_LIMIT)
    db.execute("DELETE FROM auth_events WHERE created_at <= ?", (now - _SEND_WINDOW,))
    count = db.execute(
        "SELECT count(*) FROM auth_events WHERE kind=? AND client_ip=? AND created_at>?",
        (kind, ip, now - window),
    ).fetchone()[0]
    if count >= limit:
        raise HTTPException(status_code=429, detail="Too many attempts; try later")
    if email:
        # Limit guesses per account across all clients as well as per client IP.
        account_key = "password:" + _token_digest(email)
        count = db.execute(
            "SELECT count(*) FROM auth_events WHERE kind=? AND created_at>?", (account_key, now - window)
        ).fetchone()[0]
        if count >= _MAX_ATTEMPTS:
            raise HTTPException(status_code=429, detail="Too many attempts; try later")
        db.execute("INSERT INTO auth_events VALUES(?,?,?)", (account_key, ip, now))
    db.execute("INSERT INTO auth_events VALUES(?,?,?)", (kind, ip, now))


def _session(db: sqlite3.Connection, request: Request, response: Response, user: sqlite3.Row) -> Session:
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM auth_events WHERE kind=?", ("password:" + _token_digest(user["email"]),))
    db.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (now,))
    db.execute("INSERT INTO auth_sessions VALUES(?,?,?)", (_token_digest(token), user["id"], now + _SESSION_TTL))
    response.set_cookie(
        _COOKIE, token, max_age=_SESSION_TTL, httponly=True,
        secure=request.url.scheme == "https" or os.environ.get("INSPIRATION_COOKIE_SECURE", "").lower() == "true",
        samesite="strict", path="/",
    )
    return Session(email=user["email"], is_admin=bool(user["is_admin"]))


@router.post("/request-code", status_code=204)
def request_code(payload: EmailInput, request: Request) -> Response:
    now = int(time.time())
    with closing(_open_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _registration_target(db, payload.email)
        old = db.execute("SELECT last_sent FROM auth_email_sends WHERE email = ?", (payload.email,)).fetchone()
        if old and old["last_sent"] > now - _SEND_COOLDOWN:
            raise HTTPException(status_code=429, detail="Too many requests; try later")
        _attempt(db, request, "send", now)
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
    try:
        delivery = _send_code(payload.email, code)
    except Exception:
        with closing(_open_db()) as db, db:
            db.execute(
                "DELETE FROM auth_codes WHERE email=? AND code_digest=? AND last_sent=?", (payload.email, digest, now)
            )
        raise HTTPException(status_code=503, detail="Email delivery unavailable") from None
    return Response(status_code=204, headers={"X-Code-Delivery": "console"} if delivery == "console" else None)


@router.post("/register")
def register(payload: RegisterInput, request: Request, response: Response) -> Session:
    now = int(time.time())
    with closing(_open_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        user = _registration_target(db, payload.email)
        _attempt(db, request, "verify", now)
        row = db.execute("SELECT * FROM auth_codes WHERE email=?", (payload.email,)).fetchone()
        if (
            not row or row["expires_at"] <= now or row["attempts"] >= _MAX_ATTEMPTS
            or not hmac.compare_digest(row["code_digest"], _code_digest(payload.email, payload.code))
        ):
            db.execute("UPDATE auth_codes SET attempts=attempts+1 WHERE email=? AND attempts<?", (payload.email, _MAX_ATTEMPTS))
            db.commit()  # Failed attempts must survive the error response.
            raise HTTPException(status_code=400, detail="Invalid or expired verification code")

        db.execute("DELETE FROM auth_codes WHERE email=?", (payload.email,))
        password_hash = hash_password(payload.password)
        if user is None:
            db.execute(
                "INSERT INTO auth_users(id,email,created_at,password_hash) VALUES(?,?,?,?)",
                (str(uuid4()), payload.email, now, password_hash),
            )
        else:
            # Bind the first password to the existing id and invalidate code-only sessions.
            db.execute("UPDATE auth_users SET password_hash=? WHERE id=?", (password_hash, user["id"]))
            db.execute("DELETE FROM auth_sessions WHERE user_id=?", (user["id"],))
        user = db.execute("SELECT * FROM auth_users WHERE email=?", (payload.email,)).fetchone()
        return _session(db, request, response, user)


@router.post("/login")
def login(payload: LoginInput, request: Request, response: Response) -> Session:
    with closing(_open_db()) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            _attempt(db, request, "login", int(time.time()), email=payload.email)
            row = db.execute("SELECT password_hash FROM auth_users WHERE email=?", (payload.email,)).fetchone()
        encoded = row["password_hash"] if row else None
        if not verify_password(payload.password, encoded):
            raise HTTPException(status_code=401, detail="Invalid credentials")

        # Derive outside the write lock, then recheck the account before issuing a session.
        with db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute(
                "SELECT * FROM auth_users WHERE email=? AND password_hash=? AND is_active=1", (payload.email, encoded)
            ).fetchone()
            if user is None:
                raise HTTPException(status_code=401, detail="Invalid credentials")
            return _session(db, request, response, user)


@router.get("/setup-status")
def setup_status() -> dict[str, bool]:
    with closing(_open_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        required = db.execute("SELECT 1 FROM auth_users WHERE is_admin=1 LIMIT 1").fetchone() is None
        if required:
            setup_token(db, create=True)
        return {"required": required}


@router.post("/setup-admin")
def setup_admin(payload: SetupInput, request: Request, response: Response) -> Session:
    with closing(_open_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM auth_users WHERE is_admin=1 LIMIT 1").fetchone():
            raise HTTPException(status_code=409, detail="Administrator already configured")
        now = int(time.time())
        _attempt(db, request, "setup", now)
        token = setup_token(db)
        if not token or not hmac.compare_digest(token, payload.token.strip().encode("utf-8")):
            db.commit()
            raise HTTPException(status_code=403, detail="Invalid setup token")
        if db.execute("SELECT 1 FROM auth_users WHERE email=?", (payload.email,)).fetchone():
            raise HTTPException(status_code=409, detail="Email already registered")
        db.execute(
            "INSERT INTO auth_users(id,email,created_at,password_hash,is_admin) VALUES(?,?,?,?,1)",
            (str(uuid4()), payload.email, now, hash_password(payload.password)),
        )
        db.execute("DELETE FROM auth_codes WHERE email=?", (payload.email,))
        user = db.execute("SELECT * FROM auth_users WHERE email=?", (payload.email,)).fetchone()
        session = _session(db, request, response, user)
        consume_setup_token(db)
        return session


def _authenticated_user(request: Request) -> sqlite3.Row:
    token = request.cookies.get(_COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise HTTPException(status_code=401, detail="Authentication required")
    with closing(_open_db()) as db:
        row = db.execute(
            "SELECT auth_users.id, auth_users.email, auth_users.is_admin FROM auth_sessions "
            "JOIN auth_users ON auth_users.id=auth_sessions.user_id "
            "WHERE token_digest=? AND expires_at>? AND auth_users.is_active=1",
            (_token_digest(token), int(time.time())),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    expected_account = request.headers.get("X-Expected-Account")
    if expected_account is not None and expected_account.strip().lower() != row["email"]:
        raise HTTPException(status_code=409, detail="Account changed")
    return row


def require_user(request: Request) -> str:
    return _authenticated_user(request)["id"]


def require_admin(request: Request) -> str:
    require_local_request(request)
    user = _authenticated_user(request)
    if not user["is_admin"]:
        raise HTTPException(status_code=403, detail="Administrator required")
    if not request.headers.get("X-Expected-Account"):
        raise HTTPException(status_code=422, detail="Expected account required")
    return user["id"]


@router.get("/me")
def current_user(request: Request) -> Session:
    user = _authenticated_user(request)
    return Session(email=user["email"], is_admin=bool(user["is_admin"]))


@router.post("/logout", status_code=204)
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
