"""Local admin settings shared by authentication, uploads and AI generation."""

from contextlib import closing
from email.message import EmailMessage
import os
from pathlib import Path
import re
import smtplib
import sqlite3
import ssl
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import auth
from app.admin_log import record
from app.database import connect
from app.local_access import require_local_request
from app.private_file import create_private_file

_KEY_ERROR = "无法读取配置，请检查本机配置密钥和数据库是否匹配。"
_AI_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"


class _SettingsRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError:
                # FastAPI's default validation response can include the entire secret-bearing body.
                raise HTTPException(422, "请检查配置字段和格式。") from None
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


router = APIRouter(
    prefix="/api/admin/settings", tags=["admin"], route_class=_SettingsRoute,
    dependencies=[Depends(require_local_request), Depends(auth.require_admin)],
)


class _PublicFields(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: int = Field(ge=0)
    registration_enabled: bool
    upload_limit_mb: int = Field(ge=1, le=4)
    ai_model: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
    vision_model: str = Field(default="", max_length=128, pattern=r"^([a-zA-Z0-9][a-zA-Z0-9._-]*)?$")
    mail_backend: Literal["console", "smtp", "disabled"]
    smtp_host: str = Field(max_length=253)
    smtp_port: int = Field(ge=1, le=65535)
    smtp_security: Literal["ssl", "starttls"]
    smtp_from: str = Field(max_length=254)
    smtp_username: str = Field(max_length=254)


class SettingsStatus(_PublicFields):
    ai_key_set: bool
    smtp_password_set: bool


class Settings(_PublicFields):
    ai_key: str = Field(default="", max_length=512, repr=False)
    smtp_password: str = Field(default="", max_length=1024, repr=False)

    def status(self) -> SettingsStatus:
        return SettingsStatus(
            **self.model_dump(include=set(_PublicFields.model_fields)),
            ai_key_set=bool(self.ai_key), smtp_password_set=bool(self.smtp_password),
        )

    def smtp_target(self) -> tuple[str, int, str, str]:
        return self.smtp_host, self.smtp_port, self.smtp_security, self.smtp_username


def _environment() -> Settings:
    backend = os.getenv("INSPIRATION_MAIL_BACKEND", "").strip().lower()
    security = os.getenv("INSPIRATION_SMTP_SECURITY", "starttls").strip().lower()
    default_port = 465 if security == "ssl" else 587
    try:
        port = int(os.getenv("INSPIRATION_SMTP_PORT", str(default_port)))
        if not 1 <= port <= 65535 or security not in ("ssl", "starttls"):
            raise ValueError
    except ValueError:
        # A bad SMTP environment must not disable password sign-in or AI.
        if backend == "smtp":
            backend = "disabled"
        port, security = 587, "starttls"
    return Settings(
        version=0, registration_enabled=True, upload_limit_mb=4,
        ai_model=os.getenv("INSPIRATION_AI_MODEL", "").strip() or "qwen-plus",
        ai_key=os.getenv("DASHSCOPE_API_KEY", "").strip(),
        mail_backend=backend if backend in ("smtp", "console") else "disabled",
        smtp_host=os.getenv("INSPIRATION_SMTP_HOST", "").strip(),
        smtp_port=port, smtp_security=security,
        smtp_from=os.getenv("INSPIRATION_SMTP_FROM", "").strip(),
        smtp_username=os.getenv("INSPIRATION_SMTP_USERNAME", ""),
        smtp_password=os.getenv("INSPIRATION_SMTP_PASSWORD", ""),
    )


def local_cipher(
    db: sqlite3.Connection, *, suffix: Literal[".settings.key", ".models.key", ".jobs.key"] = ".settings.key",
    create: bool = False,
) -> Fernet:
    path = Path(db.execute("PRAGMA database_list").fetchone()["file"] + suffix)
    try:
        if create and not path.exists():
            create_private_file(path, Fernet.generate_key())
        if path.is_symlink() or not path.is_file() or (os.name != "nt" and path.stat().st_mode & 0o077):
            raise ValueError
        with path.open("rb") as file:
            key = file.read(45)
        if len(key) != 44:
            raise ValueError
        return Fernet(key)
    except (OSError, ValueError):
        raise HTTPException(503, _KEY_ERROR) from None


def _load() -> Settings:
    with closing(connect()) as db:
        return _read(db)


def _read(db: sqlite3.Connection) -> Settings:
    # Login can read settings from another connection during a write transaction.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='admin_settings'").fetchone():
        try:
            return _environment()
        except ValidationError:
            raise HTTPException(503, "请检查服务端 AI 和邮件环境变量。") from None
    row = db.execute("SELECT ciphertext FROM admin_settings WHERE id=1").fetchone()
    if row is None:
        raise HTTPException(503, _KEY_ERROR)
    try:
        return Settings.model_validate_json(local_cipher(db).decrypt(row["ciphertext"]))
    except (InvalidToken, ValueError, TypeError):
        raise HTTPException(503, _KEY_ERROR) from None


def registration_enabled() -> bool:
    return _load().registration_enabled


def upload_limit_mb() -> int:
    return _load().upload_limit_mb


def ai_configuration() -> tuple[str, str]:
    config = _load()
    return config.ai_key, config.ai_model


def vision_configuration() -> tuple[str, str]:
    config = _load()
    return config.ai_key, config.vision_model


def _merge(current: Settings, update: Settings) -> Settings:
    if update.version != current.version:
        raise HTTPException(409, "配置已在其他页面修改，请刷新后重试。")
    if "smtp_password" not in update.model_fields_set:
        if current.smtp_password and current.smtp_target() != update.smtp_target():
            raise HTTPException(422, "修改 SMTP 服务器、端口、加密方式或用户名后，请重新输入密码或明确清除密码。")
        update.smtp_password = current.smtp_password
    if "ai_key" not in update.model_fields_set:
        update.ai_key = current.ai_key
    if "vision_model" not in update.model_fields_set:
        update.vision_model = current.vision_model
    if update.ai_key and not re.fullmatch(r"[!-~]+", update.ai_key):
        raise HTTPException(422, "请检查百炼 API Key 格式。")
    if update.smtp_host and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", update.smtp_host):
        raise HTTPException(422, "SMTP 服务器应填写主机名或 IP 地址。")
    if update.smtp_from:
        try:
            auth.EmailInput(email=update.smtp_from)
        except ValidationError:
            raise HTTPException(422, "请检查发件邮箱格式。") from None
    if any(re.search(r"[\x00-\x1f\x7f]", value) for value in (update.smtp_username, update.smtp_password, update.smtp_from)):
        raise HTTPException(422, "请检查邮件设置。")
    if update.mail_backend == "smtp":
        if not update.smtp_host or not update.smtp_from:
            raise HTTPException(422, "请填写 SMTP 服务器和发件邮箱。")
        if bool(update.smtp_username) != bool(update.smtp_password):
            raise HTTPException(422, "SMTP 用户名和密码需同时填写或同时留空。")
    update.version += 1
    return update


@router.get("")
def get_settings() -> SettingsStatus:
    return _load().status()


@router.put("")
def save_settings(payload: Settings, owner_id: str = Depends(auth.require_admin)) -> SettingsStatus:
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = _read(db)
        updated = _merge(current, payload)
        # Authenticate the whole snapshot, including the server bound to the SMTP password.
        encrypted = local_cipher(db, create=current.version == 0).encrypt(updated.model_dump_json().encode())
        db.execute("CREATE TABLE IF NOT EXISTS admin_settings (id INTEGER PRIMARY KEY CHECK(id=1), ciphertext BLOB NOT NULL)")
        db.execute(
            "INSERT INTO admin_settings VALUES(1, ?) ON CONFLICT(id) DO UPDATE SET ciphertext=excluded.ciphertext",
            (encrypted,),
        )
        record(db, owner_id, "settings_saved")
        return updated.status()


def _deliver(config: Settings, email: str, subject: str, body: str) -> None:
    if not config.smtp_host or not config.smtp_from or bool(config.smtp_username) != bool(config.smtp_password):
        raise RuntimeError("SMTP is not configured")
    mail = EmailMessage()
    mail["From"] = config.smtp_from
    mail["To"] = email
    mail["Subject"] = subject
    mail.set_content(body)
    context = ssl.create_default_context()
    if config.smtp_security == "ssl":
        smtp = smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=10, context=context)
    else:
        smtp = smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=10)
    with smtp:
        if config.smtp_security == "starttls":
            smtp.starttls(context=context)
        if config.smtp_username:
            smtp.login(config.smtp_username, config.smtp_password)
        smtp.send_message(mail)


def send_code(email: str, code: str) -> str:
    config = _load()
    if config.mail_backend == "console":
        print(f"[本地开发邮件] 验证码已发送至 {email}: {code}", flush=True)
    elif config.mail_backend == "smtp":
        _deliver(config, email, "灵感笔记注册验证码", f"你的灵感笔记注册验证码是 {code}，10 分钟内有效。请勿向他人透露。")
    else:
        raise RuntimeError("Email delivery is not configured")
    return config.mail_backend


@router.post("/test-smtp", status_code=204)
def test_smtp(owner_id: str = Depends(auth.require_admin)) -> Response:
    config = _load()
    if config.mail_backend != "smtp":
        raise HTTPException(422, "请先保存并启用 SMTP 配置。")
    with closing(auth._open_db()) as db:
        user = db.execute("SELECT email FROM auth_users WHERE id=?", (owner_id,)).fetchone()
    if user is None:
        raise HTTPException(401, "请重新登录。")
    try:
        _deliver(config, user["email"], "灵感笔记邮件测试", "收到此邮件表示当前 SMTP 配置可用。")
    except Exception:
        raise HTTPException(502, "邮件发送失败，请检查 SMTP 设置和网络。") from None
    return Response(status_code=204)


@router.post("/test-ai", status_code=204)
def test_ai() -> Response:
    key, model = ai_configuration()
    if not key:
        raise HTTPException(422, "请先保存百炼 API Key。")
    try:
        response = httpx.post(
            _AI_URL, headers={"Authorization": f"Bearer {key}"}, timeout=10, trust_env=False, follow_redirects=False,
            json={"model": model, "messages": [{"role": "user", "content": "回复好"}],
                  "enable_thinking": False, "max_tokens": 1},
        )
        if response.status_code != 200 or not isinstance(response.json()["choices"][0]["message"]["content"], str):
            raise ValueError
    except Exception:
        raise HTTPException(502, "百炼测试失败，请检查北京地域密钥、模型权限和网络。") from None
    return Response(status_code=204)
