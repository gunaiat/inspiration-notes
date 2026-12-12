"""Private, account-scoped model settings and OpenAI-compatible model discovery."""

from contextlib import closing
from dataclasses import dataclass, field
import sqlite3
from typing import Literal

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import model_http, settings
from app.auth import require_user
from app.database import connect
from app.local_access import PrivateInputRoute, require_local_request

router = APIRouter(
    prefix="/api/me/model", tags=["ai"], route_class=PrivateInputRoute,
    dependencies=[Depends(require_local_request)],
)
_DEEPSEEK = "https://api.deepseek.com"
_MISSING_KEY = "请输入个人 API Key。"


class _Endpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=0)
    provider: Literal["deepseek", "custom"]
    base_url: str = Field(min_length=1, max_length=2048)

    @model_validator(mode="after")
    def validate_endpoint(self):
        self.base_url = model_http.normalize_base(self.base_url)
        if self.provider == "deepseek" and self.base_url != _DEEPSEEK:
            raise ValueError("Invalid DeepSeek endpoint")
        return self


class DiscoveryInput(_Endpoint):
    api_key: str = Field(default="", max_length=512, pattern=r"^[!-~]*$", repr=False)

    def resolve_key(self, current: "ModelInput") -> str:
        if self.version != current.version:
            raise HTTPException(409, "模型设置已在其他页面修改，请刷新后重试。")
        if "api_key" in self.model_fields_set:
            if self.api_key and self.api_key in self.base_url:
                raise HTTPException(422, "请勿在请求基址中填写 API Key。")
            return self.api_key
        if current.api_key and (self.provider, self.base_url) != (current.provider, current.base_url):
            raise HTTPException(422, "更改服务商或请求基址后，请重新输入或明确清除个人 API Key。")
        return current.api_key


class ModelInput(DiscoveryInput):
    enabled: bool
    model: str

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        if not model_http.valid_model_id(value):
            raise ValueError("Invalid model ID")
        return value


class _SavedModel(ModelInput):
    owner_id: str


class ModelStatus(_Endpoint):
    enabled: bool
    model: str
    api_key_set: bool
    system_configured: bool
    system_model: str


def _status(config: ModelInput) -> ModelStatus:
    system_key, system_model = settings.ai_configuration()
    return ModelStatus(
        version=config.version, enabled=config.enabled, provider=config.provider, base_url=config.base_url,
        model=config.model, api_key_set=bool(config.api_key), system_configured=bool(system_key), system_model=system_model,
    )


def _read(db: sqlite3.Connection, owner_id: str) -> ModelInput:
    db.execute(
        """CREATE TABLE IF NOT EXISTS user_models (
            owner_id TEXT PRIMARY KEY REFERENCES auth_users(id) ON DELETE CASCADE,
            ciphertext BLOB NOT NULL
        )"""
    )
    row = db.execute("SELECT ciphertext FROM user_models WHERE owner_id=?", (owner_id,)).fetchone()
    if row is None:
        return ModelInput(version=0, enabled=False, provider="deepseek", base_url=_DEEPSEEK, model="deepseek-flash")
    try:
        cipher = settings.local_cipher(db, suffix=".models.key")
        config = _SavedModel.model_validate_json(cipher.decrypt(row["ciphertext"]))
        # Authenticate ownership along with the destination and key, even if rows are swapped.
        if config.owner_id != owner_id:
            raise ValueError
        return config
    except (InvalidToken, ValueError, TypeError):
        raise HTTPException(503, "无法读取个人模型设置，请检查本机密钥和数据库是否匹配。") from None


def _owner(x_expected_account: str = Header(), owner_id: str = Depends(require_user)) -> str:
    # require_user verifies the header when present. These routes also require its presence.
    return owner_id


def _load(owner_id: str = Depends(_owner)) -> ModelInput:
    with closing(connect()) as db:
        return _read(db, owner_id)


@dataclass(frozen=True)
class ModelConfig:
    api_key: str = field(repr=False)
    model: str
    base_url: str | None
    version: int


def configuration(owner_id: str, *, expected_version: int | None = None) -> ModelConfig:
    config = _load(owner_id)
    # Compare and use the very same snapshot. Another tab may switch services at any time.
    if expected_version is not None and expected_version != config.version:
        raise HTTPException(409, "Model changed")
    if config.enabled:
        return ModelConfig(config.api_key, config.model, config.base_url, config.version)
    key, model = settings.ai_configuration()
    return ModelConfig(key, model, None, config.version)


@router.get("")
def get_model(current: ModelInput = Depends(_load)) -> ModelStatus:
    return _status(current)


@router.put("")
def save_model(payload: ModelInput, owner_id: str = Depends(_owner)) -> ModelStatus:
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        payload.api_key = payload.resolve_key(_read(db, owner_id))
        if payload.enabled and not payload.api_key:
            raise HTTPException(422, _MISSING_KEY)
        if payload.api_key and payload.api_key in payload.model:
            raise HTTPException(422, "请勿在模型名中填写 API Key。")
        payload.version += 1
        config = _SavedModel(owner_id=owner_id, **payload.model_dump())
        # A new account must never recreate a lost key while other accounts still use it.
        first_save = db.execute("SELECT 1 FROM user_models LIMIT 1").fetchone() is None
        cipher = settings.local_cipher(db, suffix=".models.key", create=first_save)
        db.execute(
            "INSERT INTO user_models (owner_id, ciphertext) VALUES (?, ?) "
            "ON CONFLICT(owner_id) DO UPDATE SET ciphertext=excluded.ciphertext",
            (owner_id, cipher.encrypt(config.model_dump_json().encode())),
        )
        return _status(config)


@router.post("/models")
async def discover_models(payload: DiscoveryInput, current: ModelInput = Depends(_load)) -> dict[str, list[str]]:
    api_key = payload.resolve_key(current)
    if not api_key:
        raise HTTPException(422, _MISSING_KEY)
    try:
        return {"models": await model_http.list_models(payload.base_url, api_key)}
    except model_http.ProviderError as exc:
        raise HTTPException(502, str(exc), headers={"X-Model-Error": exc.code}) from None
