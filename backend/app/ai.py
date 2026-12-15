"""Stream AI notes without storing prompts or generated content."""

from collections.abc import AsyncIterator
from contextlib import aclosing
import json
from typing import Annotated
from urllib.parse import urlsplit

import anyio
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool
from starlette.types import Send

from app import ai_usage, bailian, user_models
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request


router = APIRouter(
    prefix="/api/ai", tags=["ai"], dependencies=[Depends(require_local_request)], route_class=PrivateInputRoute
)


class GenerationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=1, max_length=60_000)
    template: str = Field(default="", max_length=20_000)
    instructions: str = Field(default="", max_length=2_000)

    @field_validator("text")
    @classmethod
    def non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Source text cannot be blank")
        return value


class AIStatus(BaseModel):
    configured: bool
    personal: bool
    provider_host: str
    asr_configured: bool
    asr_model: str
    asr_host: str
    model: str
    model_version: int
    call_limit: int | None
    calls: int = 0
    metered_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@router.get("/status")
def get_status(response: Response, owner_id: str = Depends(require_user)) -> AIStatus:
    response.headers["Cache-Control"] = "no-store"
    config = user_models.configuration(owner_id)
    asr = user_models.asr_configuration(owner_id, expected_version=config.version)
    return AIStatus(
        configured=bool(config.api_key), model=config.model, model_version=config.version,
        personal=bool(config.base_url), provider_host=urlsplit(config.base_url).netloc if config.base_url else "",
        asr_configured=bool(asr.api_key), asr_model=asr.model,
        asr_host=urlsplit(asr.base_url).netloc if asr.base_url else "个人百炼" if asr.personal_asr else "系统百炼",
        **ai_usage.for_account(owner_id),
    )


def _line(**event) -> str:
    return json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"


async def _events(owner_id: str, payload: GenerationInput, config: user_models.ModelConfig) -> AsyncIterator[str]:
    try:
        source = bailian.stream(
            api_key=config.api_key, model=config.model, base_url=config.base_url, **payload.model_dump(),
        )
        has_text = False
        async with aclosing(source):
            async for event in source:
                if event["type"] == "delta":
                    text = event["text"]
                    has_text = has_text or bool(text.strip())
                    yield _line(type="delta", text=text)
                elif event["type"] == "done":
                    usage = event["usage"]
                    if usage is not None:
                        await run_in_threadpool(ai_usage.record_tokens, owner_id, usage)
                    break
                else:
                    raise bailian.GenerationError("生成服务返回了无法识别的数据，请重试。")
            else:
                raise bailian.GenerationError("生成连接已中断，请重试。")
        if not has_text:
            raise bailian.GenerationError("未收到有效的笔记内容，请重试。")
        yield _line(type="done", usage=usage, model=config.model)
    except bailian.GenerationError as exc:
        yield _line(type="error", message=str(exc))
    except Exception:
        yield _line(type="error", message="生成笔记失败，请稍后重试。")


class _NoteStream(StreamingResponse):
    media_type = "application/x-ndjson"

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            # A disconnect during send() leaves both generators suspended at yield.
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()


@router.post("/generate", response_class=_NoteStream)
def generate(
    payload: GenerationInput,
    x_expected_account: str = Header(),
    owner_id: str = Depends(require_user),
    x_expected_model_version: Annotated[int, Header(ge=0)] = 0,
) -> StreamingResponse:
    # require_user checks the account value. This paid operation also requires its presence.
    config = user_models.configuration(owner_id, expected_version=x_expected_model_version)
    if not config.api_key:
        raise HTTPException(status_code=503, detail="请先在模型设置中配置生成模型。")
    ai_usage.start_call(owner_id)
    return _NoteStream(
        _events(owner_id, payload, config),
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
