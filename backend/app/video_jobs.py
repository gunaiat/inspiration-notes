"""Process public Bilibili videos in the local API worker, without storing source media."""

import asyncio
from contextlib import asynccontextmanager, closing
import re
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from app import ai_usage, bailian, bilibili, long_notes, note_sources, notes, settings, speech, tasks, timestamps, user_models
from app.auth import require_user
from app.database import connect
from app.local_access import PrivateInputRoute, require_local_request

router = APIRouter(
    prefix="/api/tasks", tags=["video"], dependencies=[Depends(require_local_request)], route_class=PrivateInputRoute
)
_jobs: dict[str, asyncio.Task] = {}


class VideoInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    url: str = Field(min_length=1, max_length=2048)
    note_type: str = Field(min_length=1, max_length=60)
    template_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    template: str = Field(min_length=1, max_length=20_000, repr=False)
    instructions: str = Field(default="", max_length=2_000, repr=False)
    allow_asr: bool
    source_note_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        return bilibili.validate_url(value)


def _recover() -> None:
    # A local server restart loses in-memory workers. Never automatically repeat a paid request.
    with closing(tasks._connect()) as db, db:
        db.execute(
            "UPDATE tasks SET status='failed', message='服务已重启，请重新生成。' WHERE status IN (?,?,?)",
            tasks.ACTIVE,
        )


@asynccontextmanager
async def lifespan(_: FastAPI):
    await run_in_threadpool(_recover)
    try:
        yield
    finally:
        pending = list(_jobs.values())
        for job in pending:
            job.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


def _enqueue(
    owner: str, payload: VideoInput, version: int,
) -> tuple[tasks.Task, user_models.ModelConfig, note_sources.Source | None]:
    # Freeze the destination when the user submits. Keep credentials out of the persisted task.
    config = user_models.configuration(owner, expected_version=version)
    if not config.api_key:
        raise HTTPException(503, "请先在模型设置中配置生成模型。")
    usage = ai_usage.for_account(owner)
    if usage["call_limit"] is not None and usage["calls"] >= usage["call_limit"]:
        raise HTTPException(429, "已达到 AI 调用上限。")
    source = None
    if payload.source_note_id:
        source = note_sources.get(owner, payload.source_note_id)
        if not source or not source.transcript or source.url != payload.url:
            # Never silently switch a reuse request to billable transcription.
            raise HTTPException(409, "Source unavailable")
    task = tasks.Task(
        id=str(uuid4()), url=payload.url, status="resolving", created_at=timestamps.now(),
        note_type=payload.note_type, template_id=payload.template_id,
        message="正在读取已保存的原文" if source else "正在解析视频和查找字幕",
    )
    with closing(tasks._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute(
            "SELECT 1 FROM tasks WHERE owner_id=? AND status IN (?,?,?)", (owner, *tasks.ACTIVE)
        ).fetchone():
            raise HTTPException(409, "已有视频正在处理，请在「我的笔记」中查看。")
        db.execute(
            "INSERT INTO tasks (id,owner_id,url,status,created_at,note_type,template_id,message) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (task.id, owner, task.url, task.status, task.created_at, task.note_type, task.template_id, task.message),
        )
    return task, config, source


def _update(owner: str, task_id: str, state: str, message: str, video: bilibili.Video | None = None) -> bool:
    with closing(connect()) as db, db:
        result = db.execute(
            """UPDATE tasks SET status=?, message=?, title=coalesce(?, title), url=coalesce(?, url)
               WHERE id=? AND owner_id=? AND status IN (?,?,?)""",
            (state, message, video.title if video else None, video.url if video else None, task_id, owner, *tasks.ACTIVE),
        )
        if result.rowcount and state in tasks.ACTIVE:
            if not db.execute("SELECT 1 FROM auth_users WHERE id=? AND is_active=1", (owner,)).fetchone():
                raise HTTPException(401, "账号已停用。")
        return result.rowcount == 1


def _save(
    owner: str, task_id: str, video: bilibili.Video, markdown: str, transcript: str, kind: str, template_id: str,
) -> None:
    first, _, body = markdown.strip().partition("\n")
    heading = re.fullmatch(r"#[ \t]+(.{1,200})", first.strip())
    title = heading[1].strip() if heading and body.strip() else ""
    content = body.strip() if title else markdown.strip()
    note = notes.NoteInput(title=title or video.title[:200], content=f"视频来源：<{video.url}>\n\n{content}")
    # A cancellation can win before this transaction, but can never leave a partial note.
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute(
            "SELECT 1 FROM tasks WHERE id=? AND owner_id=? AND status='generating'", (task_id, owner)
        ).fetchone():
            return
        if not db.execute("SELECT 1 FROM auth_users WHERE id=? AND is_active=1", (owner,)).fetchone():
            raise HTTPException(401, "账号已停用。")
        saved = notes.insert_note(db, note, owner)
        note_sources.save(db, owner, saved.id, video, transcript, kind, template_id)
        db.execute(
            "UPDATE tasks SET status='completed', message='笔记已保存', note_id=? WHERE id=? AND owner_id=?",
            (saved.id, task_id, owner),
        )


async def _process(
    owner: str, task_id: str, payload: VideoInput, config: user_models.ModelConfig, source: note_sources.Source | None,
) -> None:
    if source:
        video = bilibili.Video(source.title, source.url, source.duration, transcript=source.transcript)
        kind = source.kind
    else:
        video = await bilibili.resolve(payload.url)
        kind = "captions" if video.transcript else "asr"
    text = video.transcript
    if not text and not payload.allow_asr:
        raise bilibili.VideoError("未找到公开字幕，请开启自动转写后重试。")

    async def progress(state: str, message: str) -> None:
        if not await run_in_threadpool(_update, owner, task_id, state, message, video):
            raise asyncio.CancelledError

    # Count one video job, starting immediately before the first billable operation.
    charged = False

    async def recognize(index: int, total: int) -> None:
        nonlocal charged
        await progress("transcribing", f"正在转写音频，第 {index} / {total} 段")
        if not charged:
            await run_in_threadpool(ai_usage.start_call, owner)
            charged = True

    if not text:
        asr_key = (await run_in_threadpool(settings.ai_configuration))[0] if config.base_url else config.api_key
        if not asr_key:
            raise speech.SpeechError("视频没有公开字幕，自动转写需要管理员配置百炼语音识别。")
        await progress("transcribing", "未找到公开字幕，正在提取音轨")
        text = await speech.transcribe(video.audio_url, api_key=asr_key, on_progress=recognize)
    if not text.strip() or len(text) > bilibili.MAX_TRANSCRIPT_CHARS:
        raise bilibili.VideoError("视频没有可用文字或原文超过可处理的上限，请选择其他视频或分 P。")

    async def generating(message: str) -> None:
        await progress("generating", message)

    origin = "已保存的原文" if source else "字幕" if video.transcript else "转写结果"
    await generating(f"正在根据{origin}生成{payload.note_type}")
    if not charged:
        await run_in_threadpool(ai_usage.start_call, owner)

    # All parts and the final synthesis consume one application quota slot.
    # Account for completed provider calls even if a later stage is cancelled or fails.
    totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    metered = False
    complete_usage = True
    finished = False

    async def collect(usage: dict | None) -> None:
        nonlocal metered, complete_usage
        if usage is None:
            complete_usage = False
            return
        metered = True
        for key in totals:
            totals[key] += usage[key]

    try:
        markdown = await long_notes.generate(
            text, config=config, template=payload.template, instructions=payload.instructions,
            note_type=payload.note_type, brief=payload.template_id == "brief", progress=generating, record_usage=collect,
        )
        finished = True
    finally:
        if metered:
            await run_in_threadpool(ai_usage.record_tokens, owner, totals, complete=finished and complete_usage)
    await run_in_threadpool(_save, owner, task_id, video, markdown, text, kind, payload.template_id)


async def _run(
    owner: str, task_id: str, payload: VideoInput, config: user_models.ModelConfig, source: note_sources.Source | None,
) -> None:
    try:
        async with asyncio.timeout(3600):
            await _process(owner, task_id, payload, config, source)
        return
    except asyncio.CancelledError:
        await run_in_threadpool(_update, owner, task_id, "cancelled", "任务已停止")
        raise
    except (bilibili.VideoError, speech.SpeechError, bailian.GenerationError) as exc:
        message = str(exc)
    except HTTPException as exc:
        message = {401: "账号已停用。", 429: "已达到 AI 调用上限。", 503: "请检查模型配置。"}.get(
            exc.status_code, "生成服务不可用，请稍后重试。"
        )
    except TimeoutError:
        message = "处理超时，请选择更短的视频。"
    except Exception:
        message = "视频处理失败，请稍后重试。"
    await run_in_threadpool(_update, owner, task_id, "failed", message)


@router.post("/generate", status_code=202, response_model_exclude_none=True)
async def generate(
    payload: VideoInput,
    x_expected_account: str = Header(),
    owner: str = Depends(require_user),
    x_expected_model_version: Annotated[int, Header(ge=0)] = 0,
) -> tasks.Task:
    task, config, source = await run_in_threadpool(_enqueue, owner, payload, x_expected_model_version)
    job = asyncio.create_task(_run(owner, task.id, payload, config, source))
    _jobs[task.id] = job
    job.add_done_callback(lambda _: _jobs.pop(task.id, None))
    return task


@router.post("/{task_id}/cancel", response_model_exclude_none=True)
async def cancel(task_id: str, x_expected_account: str = Header(), owner: str = Depends(require_user)) -> tasks.Task:
    if await run_in_threadpool(_update, owner, task_id, "cancelled", "任务已停止"):
        job = _jobs.get(task_id)
        if job is not None:
            job.cancel()
    return await run_in_threadpool(tasks.get_task, task_id, owner)
