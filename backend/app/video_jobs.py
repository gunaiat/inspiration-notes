"""Process public Bilibili videos in the local API worker, without storing source media."""

import asyncio
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass, field
import re
import sqlite3
from time import time
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from app import ai_usage, bailian, bilibili, long_notes, note_sources, notes, settings, speech, tasks, timestamps, user_models
from app import frames, video_checkpoints as checkpoints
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
    precise_asr: bool = False
    auto_frames: bool = False
    source_note_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        return bilibili.validate_url(value)


class _Request(BaseModel):
    # Keep the destination, never the API key. Rotating a key for this same model is allowed.
    payload: VideoInput
    model: str
    base_url: str | None


@dataclass(repr=False)
class _Work:
    payload: VideoInput
    config: user_models.ModelConfig
    source: note_sources.Source | None
    asr: dict[int, str] = field(default_factory=dict)
    chapters: dict[int, str] = field(default_factory=dict)
    final: str | None = None


def _recover() -> None:
    # A local server restart loses in-memory workers. Never automatically repeat a paid request.
    with closing(tasks._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        # Drop the last unfinished interval rather than counting downtime. Explicit confirmation
        # is still required to submit another request, including after a hard shutdown.
        db.execute(
            """UPDATE video_progress SET running_since=NULL,
                   usage_incomplete=max(usage_incomplete,
                       charged=1 AND task_id IN (SELECT id FROM tasks WHERE status='generating')
                       AND task_id NOT IN (SELECT task_id FROM video_checkpoints WHERE stage='final'))
               WHERE running_since IS NOT NULL"""
        )
        db.execute(
            """UPDATE tasks SET status='failed', message=CASE WHEN id IN (SELECT task_id FROM video_progress)
                   THEN '服务已重启，可从断点继续。' ELSE '服务已重启，请重新生成。' END
               WHERE status IN (?,?,?)""",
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


def _ensure_idle(db: sqlite3.Connection, owner: str) -> None:
    if db.execute(
        "SELECT 1 FROM tasks WHERE owner_id=? AND status IN (?,?,?)", (owner, *tasks.ACTIVE)
    ).fetchone():
        raise HTTPException(409, "已有视频正在处理，请在「我的笔记」中查看。")


def _check_limit(owner: str) -> None:
    usage = ai_usage.for_account(owner)
    if usage["call_limit"] is not None and usage["calls"] >= usage["call_limit"]:
        raise HTTPException(429, "已达到 AI 调用上限。")


def _enqueue(owner: str, payload: VideoInput, version: int) -> tuple[tasks.Task, _Work]:
    # Freeze the destination when the user submits. Keep credentials out of the persisted task.
    config = user_models.configuration(owner, expected_version=version)
    if not config.api_key:
        raise HTTPException(503, "请先在模型设置中配置生成模型。")
    _check_limit(owner)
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
        _ensure_idle(db, owner)
        db.execute(
            "INSERT INTO tasks (id,owner_id,url,status,created_at,note_type,template_id,message) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (task.id, owner, task.url, task.status, task.created_at, task.note_type, task.template_id, task.message),
        )
        db.execute("INSERT INTO video_progress(task_id, running_since) VALUES(?,?)", (task.id, time()))
        request = _Request(payload=payload, model=config.model, base_url=config.base_url)
        checkpoints.write(db, owner, task.id, "request", request.model_dump_json())
        if source:
            checkpoints.write(db, owner, task.id, "source", source.model_dump_json())
    return task, _Work(payload, config, source)


def _resume(owner: str, task_id: str) -> tuple[tasks.Task, _Work]:
    with closing(tasks._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT status, charged, url, completed_asr, completed_chapters
               FROM tasks LEFT JOIN video_progress ON id=task_id
               WHERE id=? AND owner_id=?""", (task_id, owner),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Task not found")
        if row["status"] not in ("failed", "cancelled") or task_id in _jobs:
            raise HTTPException(409, "Task unavailable")
        _ensure_idle(db, owner)
        parts = checkpoints.read(db, owner, task_id)
        try:
            request = _Request.model_validate_json(parts["request"][0])
            source = note_sources.Source.model_validate_json(parts["source"][0]) if "source" in parts else None
            final = parts["final"][0] if "final" in parts else None
            if not source and (request.payload.source_note_id or "chapter" in parts or final):
                raise ValueError
            if source and (not source.transcript or source.url != row["url"]):
                raise ValueError
            # Never silently repeat a paid segment when its saved data has been lost.
            for stage, count in (("asr", row["completed_asr"]), ("chapter", row["completed_chapters"])):
                if sorted(parts.get(stage, {})) != list(range(1, count + 1)):
                    raise ValueError
            # A short link may resolve differently later. Keep the already resolved video and part.
            request.payload.url = bilibili.validate_url(row["url"])
        except (ValueError, KeyError):
            raise HTTPException(409, "Source unavailable") from None
        config = user_models.configuration(owner)
        if final is None:
            if (config.model, config.base_url) != (request.model, request.base_url):
                raise HTTPException(409, "Model changed")
            if not config.api_key:
                raise HTTPException(503, "请先在模型设置中配置生成模型。")
        if not row["charged"]:
            _check_limit(owner)
        db.execute("UPDATE tasks SET status='resolving', message='正在恢复任务' WHERE id=?", (task_id,))
        checkpoints.tick(db, task_id, running=True)
    return tasks.get_task(task_id, owner), _Work(
        request.payload, config, source, parts.get("asr", {}), parts.get("chapter", {}), final,
    )


def _update(owner: str, task_id: str, state: str, message: str, video: bilibili.Video | None = None) -> bool:
    with closing(connect()) as db, db:
        if state not in tasks.ACTIVE:
            db.execute(
                """UPDATE video_progress SET usage_incomplete=1
                   WHERE charged=1 AND task_id IN (SELECT id FROM tasks WHERE id=? AND owner_id=? AND status='generating')
                   AND task_id NOT IN (SELECT task_id FROM video_checkpoints WHERE stage='final')""",
                (task_id, owner),
            )
        result = db.execute(
            """UPDATE tasks SET status=?, message=?, title=coalesce(?, title), url=coalesce(?, url)
               WHERE id=? AND owner_id=? AND status IN (?,?,?)""",
            (state, message, video.title if video else None, video.url if video else None, task_id, owner, *tasks.ACTIVE),
        )
        if result.rowcount:
            checkpoints.tick(db, task_id, running=state in tasks.ACTIVE)
        if result.rowcount and state in tasks.ACTIVE:
            if not db.execute("SELECT 1 FROM auth_users WHERE id=? AND is_active=1", (owner,)).fetchone():
                raise HTTPException(401, "账号已停用。")
        return result.rowcount == 1


def _save(
    owner: str, task_id: str, source: note_sources.Source, markdown: str, template_id: str,
    images: list[tuple[int, bytes]] | None, message: str,
) -> None:
    first, _, body = markdown.strip().partition("\n")
    heading = re.fullmatch(r"#[ \t]+(.{1,200})", first.strip())
    title = heading[1].strip() if heading and body.strip() else ""
    content = body.strip() if title else markdown.strip()
    note = notes.NoteInput(title=title or source.title[:200], content=f"视频来源：<{source.url}>\n\n{content}")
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
        video = bilibili.Video(source.title, source.url, source.duration)
        note_sources.save(db, owner, saved.id, video, source.transcript, source.kind, template_id, precise=source.precise)
        if images:
            frames.insert_images(db, saved.id, "auto", images)
        checkpoints.finish(db, owner, task_id)
        db.execute(
            "UPDATE tasks SET status='completed', message=?, note_id=? WHERE id=? AND owner_id=?",
            (message, saved.id, task_id, owner),
        )


async def _process(owner: str, task_id: str, work: _Work) -> None:
    payload, config, source = work.payload, work.config, work.source
    if source:
        video = bilibili.Video(source.title, source.url, source.duration, transcript=source.transcript)
    else:
        video = await bilibili.resolve(payload.url)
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
            await run_in_threadpool(checkpoints.charge, owner, task_id)
            charged = True

    async def segment(index: int, data: str) -> None:
        await run_in_threadpool(checkpoints.store, owner, task_id, "asr", data, index)

    if not text:
        asr_key = (await run_in_threadpool(settings.ai_configuration))[0] if config.base_url else config.api_key
        if not asr_key:
            raise speech.SpeechError("视频没有公开字幕，自动转写需要管理员配置百炼语音识别。")
        await progress("transcribing", "未找到公开字幕，正在提取音轨")
        text = await speech.transcribe(
            video.audio_url, api_key=asr_key, on_progress=recognize, precise=payload.precise_asr,
            completed=work.asr, on_checkpoint=segment,
        )
    if not text.strip() or len(text) > bilibili.MAX_TRANSCRIPT_CHARS:
        raise bilibili.VideoError("视频没有可用文字或原文超过可处理的上限，请选择其他视频或分 P。")

    async def generating(message: str) -> None:
        await progress("generating", message)

    async def collect(usage: dict | None) -> None:
        await run_in_threadpool(checkpoints.collect, owner, task_id, usage)

    async def chapter(index: int, data: str) -> None:
        await run_in_threadpool(checkpoints.store, owner, task_id, "chapter", data, index)

    origin = "已保存的原文" if source else "字幕" if video.transcript else "转写结果"
    await generating("正在保存笔记" if work.final else f"正在根据{origin}生成{payload.note_type}")
    if not source:
        source = note_sources.Source(
            title=video.title, url=video.url, duration=video.duration, transcript=text,
            kind="captions" if video.transcript else "asr", template_id=payload.template_id,
            precise=not video.transcript and payload.precise_asr,
        )
        await run_in_threadpool(checkpoints.store, owner, task_id, "source", source.model_dump_json())
    markdown = work.final
    if markdown is None:
        if not charged:
            await run_in_threadpool(checkpoints.charge, owner, task_id)
        markdown = await long_notes.generate(
            text, config=config, template=payload.template, instructions=payload.instructions,
            note_type=payload.note_type, brief=payload.template_id == "brief", progress=generating, record_usage=collect,
            completed=work.chapters, on_chapter=chapter,
        )
        await run_in_threadpool(checkpoints.store, owner, task_id, "final", markdown)
    images = None
    message = "笔记已保存"
    if payload.auto_frames:
        await generating("正文已完成，正在提取关键画面")
        try:
            images = await frames.extract_images(owner, task_id, source)
            message = f"笔记已保存，已插入 {len(images)} 张关键画面"
        except HTTPException as exc:
            # Image extraction is optional. Never lose a complete paid result for an unavailable MP4.
            reason = {
                413: "视频超过 512 MiB", 422: "没有可用画面", 429: "另一任务正在提取画面",
                502: "无法直接读取视频", 503: "无法处理视频文件", 504: "提取画面超时",
            }.get(exc.status_code, "提取画面失败")
            message = f"正文已保存。{reason}，可在「关键画面」中重试或手动截图。"
    await run_in_threadpool(_save, owner, task_id, source, markdown, payload.template_id, images, message)


async def _run(owner: str, task_id: str, work: _Work) -> None:
    try:
        async with asyncio.timeout(3600):
            await _process(owner, task_id, work)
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


def _launch(owner: str, task: tasks.Task, work: _Work) -> tasks.Task:
    job = asyncio.create_task(_run(owner, task.id, work))
    _jobs[task.id] = job
    job.add_done_callback(lambda _: _jobs.pop(task.id, None))
    return task


@router.post("/generate", status_code=202, response_model_exclude_none=True)
async def generate(
    payload: VideoInput,
    x_expected_account: str = Header(),
    owner: str = Depends(require_user),
    x_expected_model_version: Annotated[int, Header(ge=0)] = 0,
) -> tasks.Task:
    task, work = await run_in_threadpool(_enqueue, owner, payload, x_expected_model_version)
    return _launch(owner, task, work)


@router.post("/{task_id}/resume", status_code=202, response_model_exclude_none=True)
async def resume(task_id: str, x_expected_account: str = Header(), owner: str = Depends(require_user)) -> tasks.Task:
    task, work = await run_in_threadpool(_resume, owner, task_id)
    return _launch(owner, task, work)


@router.post("/{task_id}/cancel", response_model_exclude_none=True)
async def cancel(task_id: str, x_expected_account: str = Header(), owner: str = Depends(require_user)) -> tasks.Task:
    if await run_in_threadpool(_update, owner, task_id, "cancelled", "任务已停止"):
        job = _jobs.get(task_id)
        if job is not None:
            job.cancel()
    return await run_in_threadpool(tasks.get_task, task_id, owner)
