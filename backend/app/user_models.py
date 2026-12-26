"""Private, account-scoped model settings and OpenAI-compatible model discovery."""

from contextlib import closing
from dataclasses import dataclass, field
import sqlite3
from typing import Annotated, Literal

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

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
DEFAULT_ASR_MODEL = "qwen-audio-3.1-asr-flash"


def _model_id(value: str) -> str:
    if not model_http.valid_model_id(value):
        raise ValueError("Invalid model ID")
    return value


ModelId = Annotated[str, AfterValidator(_model_id)]
ApiKey = Annotated[str, Field(max_length=512, pattern=r"^[!-~]*$", repr=False)]


class _AsrChoice(BaseModel):
    """An explicit personal ASR choice without a base URL uses Beijing Bailian."""

    model_config = ConfigDict(extra="forbid", strict=True)
    model: ModelId
    base_url: Annotated[str, AfterValidator(model_http.normalize_base)] | None = None


class _AsrInput(_AsrChoice):
    api_key: ApiKey = ""

    def resolve_key(self, current: "_AsrInput | None") -> str:
        if "api_key" in self.model_fields_set:
            return self.api_key
        if current and self.base_url == current.base_url:
            return current.api_key
        return ""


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
    api_key: ApiKey = ""

    def resolve_key(self, current: "ModelInput", *, asr: bool = False) -> str:
        if self.version != current.version:
            raise HTTPException(409, "模型设置已在其他页面修改，请刷新后重试。")
        if asr and self.provider != "custom":
            raise HTTPException(422, "只有自定义语音服务支持获取模型列表。")
        keys = (self.api_key, current.api_key, current.asr.api_key if current.asr else "")
        if any(key and key in self.base_url for key in keys):
            raise HTTPException(422, "请勿在请求基址中填写 API Key。")
        if "api_key" in self.model_fields_set:
            return self.api_key
        if asr:
            if current.asr and self.base_url == current.asr.base_url:
                return current.asr.api_key
            return ""
        if current.api_key and (self.provider, self.base_url) != (current.provider, current.base_url):
            raise HTTPException(422, "更改服务商或请求基址后，请重新输入或明确清除个人 API Key。")
        return current.api_key


class ModelListInput(DiscoveryInput):
    target: Literal["text", "asr"] = "text"


class ModelInput(DiscoveryInput):
    enabled: bool
    model: ModelId
    asr: _AsrInput | None = None


class _SavedModel(ModelInput):
    owner_id: str


class ModelStatus(_Endpoint):
    enabled: bool
    model: str
    api_key_set: bool
    system_configured: bool
    system_model: str
    asr: _AsrChoice | None = None


def _status(config: ModelInput) -> ModelStatus:
    system_key, system_model = settings.ai_configuration()
    return ModelStatus(
        version=config.version, enabled=config.enabled, provider=config.provider, base_url=config.base_url,
        model=config.model, api_key_set=bool(config.api_key), system_configured=bool(system_key), system_model=system_model,
        asr=_AsrChoice(model=config.asr.model, base_url=config.asr.base_url) if config.asr else None,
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
    personal_asr: bool = False


def _snapshot(owner_id: str, expected_version: int | None) -> ModelInput:
    config = _load(owner_id)
    # Compare and use the very same snapshot. Another tab may switch services at any time.
    if expected_version is not None and expected_version != config.version:
        raise HTTPException(409, "Model changed")
    return config


def configuration(owner_id: str, *, expected_version: int | None = None) -> ModelConfig:
    config = _snapshot(owner_id, expected_version)
    if config.enabled:
        return ModelConfig(config.api_key, config.model, config.base_url, config.version)
    key, model = settings.ai_configuration()
    return ModelConfig(key, model, None, config.version)


def asr_configuration(owner_id: str, *, expected_version: int | None = None) -> ModelConfig:
    config = _snapshot(owner_id, expected_version)
    if config.enabled and config.asr:
        asr = config.asr
        return ModelConfig(asr.api_key, asr.model, asr.base_url, config.version, personal_asr=True)
    key, _ = settings.ai_configuration()
    return ModelConfig(key, DEFAULT_ASR_MODEL, None, config.version)


VideoMode = Literal["default", "system", "personal"]


def video_configuration(
    owner_id: str, mode: VideoMode, *, expected_version: int | None = None,
) -> tuple[ModelConfig, ModelConfig]:
    """Resolve both services for this task without changing the account's defaults."""
    saved = _snapshot(owner_id, expected_version)
    personal = saved.enabled if mode == "default" else mode == "personal"
    if personal:
        text = ModelConfig(saved.api_key, saved.model, saved.base_url, saved.version)
        if saved.asr:
            asr = saved.asr
            return text, ModelConfig(asr.api_key, asr.model, asr.base_url, saved.version, personal_asr=True)
    key, model = settings.ai_configuration()
    if not personal:
        text = ModelConfig(key, model, None, saved.version)
    return text, ModelConfig(key, DEFAULT_ASR_MODEL, None, saved.version)


@router.get("", response_model_exclude_none=True)
def get_model(current: ModelInput = Depends(_load)) -> ModelStatus:
    return _status(current)


def _merge(payload: ModelInput, current: ModelInput) -> None:
    payload.api_key = payload.resolve_key(current)
    if payload.enabled and not payload.api_key:
        raise HTTPException(422, _MISSING_KEY)
    # Older clients and the system-mode switch can omit ASR. Explicit null clears it.
    if "asr" not in payload.model_fields_set:
        payload.asr = current.asr
    if not payload.api_key:
        payload.asr = None
    visible = [payload.model, payload.base_url]
    keys = [current.api_key, payload.api_key]
    if current.asr:
        keys.append(current.asr.api_key)
    if payload.asr:
        asr = payload.asr
        asr.api_key = asr.resolve_key(current.asr)
        if not asr.api_key:
            raise HTTPException(422, "请填写语音识别模型的 API Key。")
        visible.extend([asr.model, asr.base_url or ""])
        keys.append(asr.api_key)
    if any(key and key in field for key in keys for field in visible):
        raise HTTPException(422, "请勿在模型名或请求基址中填写 API Key。")


@router.put("", response_model_exclude_none=True)
def save_model(payload: ModelInput, owner_id: str = Depends(_owner)) -> ModelStatus:
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _merge(payload, _read(db, owner_id))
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
async def discover_models(payload: ModelListInput, current: ModelInput = Depends(_load)) -> dict[str, list[str]]:
    api_key = payload.resolve_key(current, asr=payload.target == "asr")
    if not api_key:
        raise HTTPException(422, _MISSING_KEY)
    try:
        return {"models": await model_http.list_models(payload.base_url, api_key)}
    except model_http.ProviderError as exc:
        raise HTTPException(502, str(exc), headers={"X-Model-Error": exc.code}) from None
