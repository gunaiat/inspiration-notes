"""Stream AI notes without storing prompts or generated content."""

from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, closing, contextmanager
import json
import os
import sqlite3

import anyio
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool
from starlette.types import Send

from app import bailian
from app.auth import require_user
from app.database import connect
from app.local_access import require_local_request


class _PrivateRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                # The default validation response includes the rejected input.
                raise HTTPException(status_code=422, detail="请检查账号、原文和生成参数。") from None

        return handle


router = APIRouter(
    prefix="/api/ai", tags=["ai"], dependencies=[Depends(require_local_request)], route_class=_PrivateRoute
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
    model: str
    calls: int = 0
    metered_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


def _configuration() -> tuple[str, str]:
    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    model = os.environ.get("INSPIRATION_AI_MODEL", "").strip() or "qwen-plus"
    return key, model


@contextmanager
def _database() -> Iterator[sqlite3.Connection]:
    with closing(connect()) as db, db:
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
        yield db


def _start_call(owner_id: str) -> None:
    with _database() as db:
        db.execute(
            "INSERT INTO ai_usage (owner_id, calls) VALUES (?, 1) "
            "ON CONFLICT(owner_id) DO UPDATE SET calls = calls + 1", (owner_id,)
        )


def _record_usage(owner_id: str, usage: dict[str, int]) -> None:
    with _database() as db:
        db.execute(
            """UPDATE ai_usage SET metered_calls = metered_calls + 1,
                prompt_tokens = prompt_tokens + ?, completion_tokens = completion_tokens + ?,
                total_tokens = total_tokens + ? WHERE owner_id = ?""",
            (usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"], owner_id),
        )


@router.get("/status")
def get_status(response: Response, owner_id: str = Depends(require_user)) -> AIStatus:
    response.headers["Cache-Control"] = "no-store"
    key, model = _configuration()
    with _database() as db:
        row = db.execute(
            "SELECT calls, metered_calls, prompt_tokens, completion_tokens, total_tokens "
            "FROM ai_usage WHERE owner_id = ?", (owner_id,)
        ).fetchone()
    return AIStatus(configured=bool(key), model=model, **(dict(row) if row else {}))


def _line(**event) -> str:
    return json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"


async def _events(owner_id: str, payload: GenerationInput, key: str, model: str) -> AsyncIterator[str]:
    try:
        # Commit before contacting the provider, without holding a lock during the stream.
        await run_in_threadpool(_start_call, owner_id)
        source = bailian.stream(api_key=key, model=model, **payload.model_dump())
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
                        await run_in_threadpool(_record_usage, owner_id, usage)
                    break
                else:
                    raise bailian.GenerationError("生成服务返回了无法识别的数据，请重试。")
            else:
                raise bailian.GenerationError("生成连接已中断，请重试。")
        if not has_text:
            raise bailian.GenerationError("未收到有效的笔记内容，请重试。")
        yield _line(type="done", usage=usage, model=model)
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
) -> StreamingResponse:
    # require_user checks the account value. This paid operation also requires its presence.
    key, model = _configuration()
    if not key:
        raise HTTPException(status_code=503, detail="尚未配置百炼 API Key。")
    return _NoteStream(
        _events(owner_id, payload, key, model),
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
