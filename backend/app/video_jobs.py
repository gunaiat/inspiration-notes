"""Process public links and temporary, account-private media in the local API worker."""

import asyncio
from contextlib import asynccontextmanager, closing, contextmanager
from dataclasses import dataclass, field
import re
import sqlite3
from time import time
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from app import ai_usage, bailian, bilibili, long_notes, note_sources, notes, speech, tasks, timestamps, user_models
from app import note_versions, organization, video_cache, video_checkpoints as checkpoints
from app import local_media, media, platforms, subtitle_quality, task_activity, video_materials
from app.auth import require_user
from app.database import connect
from app.local_access import PrivateInputRoute, require_local_request
from app.note_layout import format_note
from app.video_preferences import Depth, WritingStyle
from app.video_selection import Ranges, Selection, correct

router = APIRouter(
    prefix="/api/tasks", tags=["video"], dependencies=[Depends(require_local_request)], route_class=PrivateInputRoute
)
_jobs: dict[str, asyncio.Task] = {}


class VideoInput(Selection):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    url: str = Field(min_length=1, max_length=2048)
    note_type: str = Field(min_length=1, max_length=60)
    template_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    template: str = Field(min_length=1, max_length=20_000, repr=False)
    instructions: str = Field(default="", max_length=2_000, repr=False)
    model_mode: user_models.VideoMode = "default"
    cache_mode: Literal["auto", "only", "refresh"] = "auto"
    detail: Depth = "standard"
    # Old clients omitted this field when requesting V1. The workspace sends V3 explicitly.
    prompt_version: Literal[1, 2, 3] = 1
    writing: WritingStyle | None = None
    allow_asr: bool = True
    precise_asr: bool = True
    # Accept old clients and encrypted checkpoints. No frame extraction.
    auto_frames: bool = Field(default=False, exclude=True)
    source_note_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    expected_source_version: int | None = Field(default=None, ge=0)
    fresh_audio: bool = False
    supplement: video_materials.Supplement | None = Field(default=None, repr=False)
    repair_ranges: Ranges = Field(default=(), max_length=10, strict=False)

    @field_validator("repair_ranges", mode="before")
    @classmethod
    def repair_pairs(cls, value):
        return Selection.pairs(value)

    @property
    def file_url(self) -> str | None:
        if self.supplement:
            return self.supplement.media_url
        return self.url if media.local(self.url) else None

    @model_validator(mode="after")
    def compatible_source(self):
        if ((self.source_note_id and self.source_mode != "auto") or (self.source_mode == "asr" and not self.allow_asr)
                or (self.expected_source_version is not None and not self.source_note_id)
                or (self.fresh_audio and self.source_mode != "asr")):
            raise ValueError("Conflicting transcript sources")
        if self.supplement or self.repair_ranges:
            if self.source_note_id or self.cache_mode != "auto":
                raise ValueError("Private generation cannot use shared or saved sources")
        if self.supplement and (media.local(self.url) or (self.supplement.subtitle and self.source_mode != "auto")):
            raise ValueError("Expected a public link and a single subtitle source")
        if self.supplement and self.supplement.public_captions and self.source_mode in ("auto", "asr"):
            raise ValueError("Select a public subtitle track")
        if self.repair_ranges:
            if (not self.allow_asr or not self.precise_asr or self.source_mode == "asr"
                    or (self.source_mode == "auto" and not (self.supplement and self.supplement.subtitle))):
                raise ValueError("Choose the exact caption track before requesting transcription")
            try:
                bilibili.validate_ranges(self.repair_ranges, 359999)
            except bilibili.VideoError:
                raise ValueError("Invalid repair intervals") from None
        return self

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        return media.validate_url(value)

    @property
    def style(self) -> WritingStyle | None:
        return (self.writing or WritingStyle()) if self.prompt_version == 3 else None


class _Request(BaseModel):
    # Keep the destination, never the API key. Rotating a key for this same model is allowed.
    payload: VideoInput
    model: str
    base_url: str | None
    asr_model: str = user_models.DEFAULT_ASR_MODEL
    asr_base_url: str | None = None
    personal_asr: bool = False


def preset_for(p: VideoInput, config: user_models.ModelConfig, recognizer: user_models.ModelConfig) -> str | None:
    if (media.local(p.url) or config.base_url or recognizer.personal_asr or p.source_note_id or p.instructions or p.glossary
            or p.fresh_audio or not p.allow_asr or not p.precise_asr or p.supplement or p.repair_ranges):
        return None
    return video_cache.preset_key(p.template_id, p.note_type, p.template, p.detail, p.prompt_version, p.style)


@dataclass(repr=False)
class _Work:
    payload: VideoInput
    config: user_models.ModelConfig
    source: note_sources.Source | None
    recognizer: user_models.ModelConfig
    asr: dict[int, str] = field(default_factory=dict)
    chapters: dict[int, str] = field(default_factory=dict)
    final: str | None = None
    charged: bool = False

    @property
    def preset(self) -> str | None:
        return preset_for(self.payload, self.config, self.recognizer)


def _recover() -> None:
    # A local server restart loses in-memory workers. Never automatically repeat a paid request.
    with closing(tasks._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        tasks.purge_deleted_notes(db)
        db.execute("UPDATE video_activity SET started=NULL WHERE started IS NOT NULL")
        db.execute(
            """UPDATE video_batch_items SET paused=1 WHERE paused=0 AND task_id IN
               (SELECT id FROM tasks WHERE status='queued')"""
        )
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
    from app import video_batches

    async with local_media.lifespan():
        await run_in_threadpool(_recover)
        try:
            yield
        finally:
            await video_batches.stop_workers()
            pending = list(_jobs.values())
            for job in pending:
                job.cancel()
            await asyncio.gather(*pending, return_exceptions=True)


def _ensure_idle(db: sqlite3.Connection, owner: str, *, claiming: bool = False) -> None:
    if db.execute(
        "SELECT 1 FROM tasks WHERE owner_id=? AND status IN (?,?,?)", (owner, *tasks.ACTIVE)
    ).fetchone():
        raise HTTPException(409, "已有视频正在处理，请在「我的笔记」中查看。")
    if not claiming and db.execute(
        "SELECT 1 FROM tasks WHERE owner_id=? AND status='queued'", (owner,)
    ).fetchone():
        raise HTTPException(409, "请先完成或取消批量生成队列。")


def _check_limit(owner: str) -> None:
    usage = ai_usage.for_account(owner)
    if usage["call_limit"] is not None and usage["calls"] >= usage["call_limit"]:
        raise HTTPException(429, "已达到 AI 调用上限。")


@contextmanager
def _transaction(owner: str, task_id: str):
    claimed = None

    def claim(url: str) -> str:
        nonlocal claimed
        title = local_media.claim(owner, url, task_id)
        claimed = url
        return title

    try:
        with closing(tasks._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db, claim
    except BaseException:
        if claimed:
            local_media.release(owner, claimed, task_id)
        raise


def _enqueue(owner: str, payload: VideoInput, version: int) -> tuple[tasks.Task, _Work]:
    # Freeze the destination when the user submits. Keep credentials out of the persisted task.
    config, recognizer = user_models.video_configuration(owner, payload.model_mode, expected_version=version)
    if not config.api_key and payload.cache_mode != "only":
        raise HTTPException(503, "请先在模型设置中配置生成模型。")
    if payload.cache_mode == "only":
        preset = preset_for(payload, config, recognizer)
        snapshot = video_cache.matching(payload.url, preset, payload) if preset else None
        if not snapshot or not snapshot.markdown or not snapshot.model:
            raise HTTPException(409, "Cache unavailable")
    source = None
    if payload.source_note_id:
        source = note_sources.get(owner, payload.source_note_id)
        if not source or not source.transcript or source.url.removesuffix("?p=1") != payload.url.removesuffix("?p=1"):
            # Never silently switch a reuse request to billable transcription.
            raise HTTPException(409, "Source unavailable")
        if payload.expected_source_version is not None and payload.expected_source_version != source.version:
            raise HTTPException(409, "Source changed")
        # The encrypted source and the task URL must remain identical on retries.
        payload.url = source.url
        if payload.ranges:
            if (source.selection or payload.ranges[-1][1] > source.duration
                    or source.kind == "asr" and not source.precise):
                raise HTTPException(409, "Source unavailable")
            try:
                excerpt = bilibili.slice_transcript(source.transcript, payload.ranges)
            except bilibili.VideoError:
                raise HTTPException(409, "Empty selection") from None
            if not excerpt.strip():
                raise HTTPException(409, "Empty selection")
            source = source.model_copy(update={"transcript": excerpt, "selection": payload.selection})
        if payload.glossary:
            try:
                source = source.model_copy(update={"transcript": correct(source.transcript, payload.glossary)})
            except bilibili.VideoError as exc:
                raise HTTPException(422, str(exc)) from None
    work = _Work(payload, config, source, recognizer)
    # A complete cache hit is available even when the account has no paid calls left.
    if not work.preset or payload.cache_mode == "refresh":
        _check_limit(owner)
    task = tasks.Task(
        id=str(uuid4()), url=payload.url, status="resolving", created_at=timestamps.now(),
        note_type=payload.note_type, template_id=payload.template_id, model=config.model,
        message="正在查找系统缓存" if work.preset else "正在读取已保存的原文" if source else "正在解析视频和查找字幕",
    )
    with _transaction(owner, task.id) as (db, claim):
        _ensure_idle(db, owner)
        if payload.supplement:
            task.title = payload.supplement.title or None
            if payload.file_url:
                filename = claim(payload.file_url)
                task.title = task.title or filename
            task.message = "正在检查补充素材"
        elif media.local(payload.url):
            task.title = source.title if source else claim(payload.url)
            if not source:
                task.message = "正在读取文件并检查内置字幕"
        db.execute(
            "INSERT INTO tasks (id,owner_id,url,status,created_at,note_type,template_id,message,model,title) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (task.id, owner, task.url, task.status, task.created_at, task.note_type, task.template_id,
             task.message, task.model, task.title),
        )
        db.execute("INSERT INTO video_progress(task_id, running_since) VALUES(?,?)", (task.id, time()))
        task_activity.record(db, task.id, "resolve")
        request = _Request(
            payload=payload, model=config.model, base_url=config.base_url, asr_model=recognizer.model,
            asr_base_url=recognizer.base_url, personal_asr=recognizer.personal_asr,
        )
        checkpoints.write(db, owner, task.id, "request", request.model_dump_json())
        if payload.supplement and payload.file_url:
            checkpoints.write(db, owner, task.id, "attachment", payload.file_url)
        if source:
            checkpoints.write(db, owner, task.id, "source", source.model_dump_json())
    return task, work


def _resume(owner: str, task_id: str, batch: str | None = None, attachment: str | None = None) -> tuple[tasks.Task, _Work]:
    with _transaction(owner, task_id) as (db, claim):
        row = db.execute(
            """SELECT status, charged, url, completed_asr, completed_chapters
               FROM tasks LEFT JOIN video_progress ON id=task_id
               WHERE id=? AND owner_id=?""", (task_id, owner),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Task not found")
        if batch and (row["status"] != "queued" or not db.execute(
            "SELECT 1 FROM video_batch_items WHERE task_id=? AND batch_id=? AND paused=0", (task_id, batch)
        ).fetchone()):
            raise HTTPException(409, "Queue changed")
        if (not batch and row["status"] not in ("failed", "cancelled", "paused")) or task_id in _jobs:
            raise HTTPException(409, "Task unavailable")
        _ensure_idle(db, owner, claiming=bool(batch))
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
            request.payload.url = media.validate_url(row["url"])
        except (ValueError, KeyError):
            raise HTTPException(409, "Source unavailable") from None
        expected = request.payload.supplement.media_url if not source and request.payload.supplement else None
        if expected != attachment:
            raise HTTPException(409, "Attachment mismatch")
        config, recognizer = user_models.video_configuration(owner, request.payload.model_mode)
        if final is None:
            if (config.model, config.base_url) != (request.model, request.base_url):
                raise HTTPException(409, "Model changed")
            if not config.api_key and request.payload.cache_mode != "only":
                raise HTTPException(503, "请先在模型设置中配置生成模型。")
        else:
            # This draft was already written by the original model. No new call is needed.
            config = user_models.ModelConfig("", request.model, request.base_url, config.version)
        if not source and (request.asr_model, request.asr_base_url, request.personal_asr) != (
            recognizer.model, recognizer.base_url, recognizer.personal_asr,
        ):
            raise HTTPException(409, "Model changed")
        if not row["charged"] and request.payload.cache_mode != "only" and not batch:
            _check_limit(owner)
        db.execute("UPDATE tasks SET status='resolving', message=?, model=? WHERE id=?",
                   ("正在开始队列任务" if batch else "正在恢复任务", request.model, task_id))
        checkpoints.tick(db, task_id, running=True)
        task_activity.record(db, task_id, "resolve")
        if not source and request.payload.file_url:
            claim(request.payload.file_url)
    return tasks.get_task(task_id, owner), _Work(
        request.payload, config, source, recognizer, parts.get("asr", {}), parts.get("chapter", {}), final, bool(row["charged"]),
    )


def _update(owner: str, task_id: str, state: str, message: str, video: bilibili.Video | None = None,
            *, stage: str | None = None, done: int | None = None, total: int | None = None,
            asr_model: str | None = None) -> bool:
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if state == "paused" and db.execute(
            "SELECT 1 FROM video_batch_items b JOIN tasks t ON b.task_id=t.id WHERE t.id=? AND t.owner_id=?",
            (task_id, owner),
        ).fetchone():
            raise HTTPException(409, "请在批量队列中暂停。")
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
            task_activity.record(db, task_id, stage, done=done, total=total, asr_model=asr_model)
        if result.rowcount and state in tasks.ACTIVE:
            if not db.execute("SELECT 1 FROM auth_users WHERE id=? AND is_active=1", (owner,)).fetchone():
                raise HTTPException(401, "账号已停用。")
        return result.rowcount == 1


def _save(
    owner: str, task_id: str, source: note_sources.Source, markdown: str, work: _Work,
    cached_model: str | None = None,
) -> None:
    first, _, body = markdown.strip().partition("\n")
    heading = re.fullmatch(r"#[ \t]+(.{1,200})", first.strip())
    title = heading[1].strip() if heading and body.strip() else ""
    content = body.strip() if title else markdown.strip()
    if not media.local(source.url):
        content = f"视频来源：<{source.url}>\n\n{content}"
    note = notes.NoteInput(title=title or source.title[:200], content=content)
    # A cancellation can win before this transaction, but can never leave a partial note.
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute(
            "SELECT 1 FROM tasks WHERE id=? AND owner_id=? AND status='generating'", (task_id, owner)
        ).fetchone():
            return
        if not db.execute("SELECT 1 FROM auth_users WHERE id=? AND is_active=1", (owner,)).fetchone():
            raise HTTPException(401, "账号已停用。")
        model = cached_model or work.config.model
        saved = notes.insert_note(db, note, owner, model=model)
        destination = db.execute("SELECT folder_id FROM video_batch_items WHERE task_id=?", (task_id,)).fetchone()
        if destination and destination[0] and organization.folder_exists(db, owner, destination[0]):
            organization.assign_folder(db, owner, saved.id, destination[0])
        video = bilibili.Video(source.title, source.url, source.duration)
        note_sources.save(db, owner, saved.id, video, source.transcript, source.kind, work.payload.template_id,
                          precise=source.precise, detail=work.payload.detail, prompt_version=work.payload.prompt_version,
                          timestamps=bool(work.payload.style and work.payload.style.timestamps), selection=source.selection,
                          provenance=source.provenance)
        if preset := work.preset:
            if not cached_model:
                video_cache.publish(db, source, preset, model, markdown, work.payload.variant)
            video_cache.remember_alias(db, work.payload.url, source.url, work.payload.variant)
        message = video_cache.HIT if cached_model else "笔记已保存"
        checkpoints.finish(db, owner, task_id)
        task_activity.record(db, task_id, None)
        db.execute(
            "UPDATE tasks SET status='completed', message=?, note_id=?, model=? WHERE id=? AND owner_id=?",
            (message, saved.id, model, task_id, owner),
        )
        note_versions.record_generation(db, owner, saved.id, task_id, cached=bool(cached_model))


async def _resolve(owner: str, task_id: str, payload: VideoInput) -> bilibili.Video:
    async def read() -> bilibili.Video:
        return await video_materials.resolve(owner, payload.url, payload.source_mode, payload.ranges,
                                             payload.supplement, payload.repair_ranges)

    try:
        return await read()
    except bilibili.ConnectionFailure:
        if not await run_in_threadpool(_update, owner, task_id, "resolving", "连接中断，正在重试解析（1/1）", stage="resolve"):
            raise asyncio.CancelledError
        await asyncio.sleep(1)
        return await read()


async def _process(owner: str, task_id: str, work: _Work) -> None:
    preset = work.preset
    if not preset or work.source or work.asr:
        if work.payload.cache_mode == "only":
            raise bilibili.VideoError("系统缓存已不可用，未扣除额度。请重新检查。")
        return await _generate(owner, task_id, work)

    async def restore(snapshot: video_cache.Snapshot | None) -> bool:
        if work.payload.cache_mode == "refresh" or not snapshot or not snapshot.markdown or not snapshot.model:
            return False
        source = snapshot.source
        video = bilibili.Video(source.title, source.url, source.duration)
        if await run_in_threadpool(_update, owner, task_id, "generating", "正在保存缓存笔记", video, stage="save"):
            await run_in_threadpool(_save, owner, task_id, source, snapshot.markdown, work, snapshot.model)
        return True

    # Hits never wait for another template being generated for this video.
    previous = await run_in_threadpool(video_cache.matching, work.payload.url, preset, work.payload)
    if await restore(previous):
        return
    if work.payload.cache_mode == "only":
        raise bilibili.VideoError("系统缓存已不可用，未扣除额度。请重新检查。")
    resolved = None
    if previous:
        canonical = previous.source.url
    else:
        resolved = await _resolve(owner, task_id, work.payload)
        canonical = resolved.url
    async with video_cache.serialize(canonical):
        cached = await run_in_threadpool(video_cache.matching, canonical, preset, work.payload)
        if await restore(cached):
            return
        if cached:
            work.source = cached.source.model_copy(update={"template_id": work.payload.template_id})
        if not work.charged:
            await run_in_threadpool(_check_limit, owner)
        await _generate(owner, task_id, work, resolved)


async def _generate(owner: str, task_id: str, work: _Work, resolved: bilibili.Video | None = None) -> None:
    payload, config, source = work.payload, work.config, work.source
    if source:
        video = bilibili.Video(source.title, source.url, source.duration, transcript=source.transcript)
    else:
        video = resolved or await _resolve(owner, task_id, payload)
    text = video.transcript
    repairs = payload.repair_ranges if not source else ()
    # Unstructured transcripts have no cue boundaries to sort or deduplicate.
    if not source and re.match(r"^\[\d{2}:\d{2}:\d{2}\]", text):
        text = subtitle_quality.clean(text, video.duration, payload.ranges)
        if not text:
            raise bilibili.VideoError("没有可用的字幕，请检查时间范围或选择语音转写。")
    if not text and not payload.allow_asr:
        raise bilibili.VideoError("未找到公开字幕，请重新提交视频并使用自动转写。")

    async def progress(state: str, message: str, stage: str, **details) -> None:
        if not await run_in_threadpool(_update, owner, task_id, state, message, video, stage=stage, **details):
            raise asyncio.CancelledError

    async def prepare(stage: str, received: int, size: int | None) -> None:
        if stage == "split":
            await progress("transcribing", "正在提取音轨并分段", "split")
        else:
            message = "网络中断，正在重试下载（1/1）" if stage == "retry" else "正在下载临时音轨"
            await progress("transcribing", message, "download", done=received, total=size)

    # Count one video job, starting immediately before the first billable operation.
    charged = False

    async def recognize(index: int, total: int) -> None:
        nonlocal charged
        timed = payload.precise_asr or work.recognizer.personal_asr
        action = "补录字幕" if repairs else "转写音频"
        await progress("transcribing", f"正在{action}，第 {index} / {total} 段", "transcribe",
                       done=index - 1, total=total, asr_model=work.recognizer.model if timed else speech._STANDARD)
        if not charged:
            await run_in_threadpool(checkpoints.charge, owner, task_id)
            charged = True

    async def segment(index: int, data: str) -> None:
        await run_in_threadpool(checkpoints.store, owner, task_id, "asr", data, index)

    if not text or repairs:
        asr = work.recognizer
        if not asr.api_key:
            raise speech.SpeechError("请在模型设置中配置语音识别或联系管理员。")
        local = payload.file_url
        await prepare("split" if local else "download", 0, None)
        transcribed = await speech.transcribe(
            video.audio_url, api_key=asr.api_key, model=asr.model, base_url=asr.base_url,
            on_progress=recognize, precise=payload.precise_asr or asr.personal_asr,
            completed=work.asr, on_checkpoint=segment,
            local_path=local_media.path(owner, local) if local else None,
            external=not local and platforms.platform(video.url) != "bilibili", on_stage=prepare,
            **({"ranges": repairs or payload.ranges} if repairs or payload.ranges else {}),
            **({"allow_silence": True} if repairs else {}),
        )
        if repairs:
            extra = subtitle_quality.clean(transcribed, video.duration, repairs)
            text = subtitle_quality.combine(text, extra, video.duration, payload.ranges)
        else:
            text = transcribed
    if not source and payload.glossary:
        text = correct(text, payload.glossary)
    if not text.strip() or len(text) > bilibili.MAX_TRANSCRIPT_CHARS:
        raise bilibili.VideoError("视频没有可用文字或原文超过可处理的上限，请选择其他视频或分 P。")

    async def generating(done: int, total: int) -> None:
        if done < total:
            await progress("generating", f"正在整理第 {done + 1} / {total} 段", "write", done=done, total=total)
        else:
            await progress("generating", "正在整合各段要点并去重", "merge")

    async def collect(usage: dict | None) -> None:
        await run_in_threadpool(checkpoints.collect, owner, task_id, usage)

    async def chapter(index: int, data: str) -> None:
        await run_in_threadpool(checkpoints.store, owner, task_id, "chapter", data, index)

    origin = "已保存的原文" if source else "字幕" if video.transcript else "转写结果"
    if not work.final:
        await progress("generating", f"正在根据{origin}生成{payload.note_type}", "write")
    if not source:
        source = note_sources.Source(
            title=video.title, url=video.url, duration=video.duration, transcript=text,
            kind="captions" if video.transcript else "asr", template_id=payload.template_id,
            precise=not video.transcript and (payload.precise_asr or work.recognizer.personal_asr),
            selection=payload.selection,
            provenance=video_materials.provenance(payload.supplement, repairs),
        )
    if not work.source or (work.preset and not work.chapters and not work.final):
        await run_in_threadpool(checkpoints.store, owner, task_id, "source", source.model_dump_json())
    # A finished V3 checkpoint already contains validated local timestamps and layout repairs.
    markdown = work.final
    if markdown is not None and payload.style is None:
        markdown = format_note(markdown)
    if markdown is None:
        if not charged:
            await run_in_threadpool(checkpoints.charge, owner, task_id)
        markdown = await long_notes.generate(
            text, config=config, template=payload.template, instructions=long_notes.writing_instructions(
                payload.instructions, payload.detail, payload.prompt_version, brief=payload.template_id == "brief",
                style=payload.style,
            ),
            note_type=payload.note_type, brief=payload.template_id == "brief", progress=generating, record_usage=collect,
            completed=work.chapters, on_chapter=chapter, concise=payload.detail == "concise", style=payload.style,
        )
        await run_in_threadpool(checkpoints.store, owner, task_id, "final", markdown)
    await progress("generating", "正在保存笔记", "save")
    await run_in_threadpool(_save, owner, task_id, source, markdown, work)


async def _run(owner: str, task_id: str, work: _Work) -> None:
    try:
        async with asyncio.timeout(3600):
            await _process(owner, task_id, work)
        return
    except asyncio.CancelledError:
        # The cancel endpoint marks a task cancelled before stopping its worker.
        # Only an interrupted, still-active worker needs to be eligible for retry.
        await run_in_threadpool(_update, owner, task_id, "failed", "服务中断，可从断点继续。")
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

    def cleanup(_: asyncio.Task) -> None:
        _jobs.pop(task.id, None)
        if work.payload.file_url:
            local_media.release(owner, work.payload.file_url, task.id)

    job.add_done_callback(cleanup)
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


class ResumeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attachment: str = Field(pattern=r"^local-media://[0-9a-f]{64}$")


@router.post("/{task_id}/resume", status_code=202, response_model_exclude_none=True)
async def resume(task_id: str, payload: ResumeInput | None = None, x_expected_account: str = Header(),
                 owner: str = Depends(require_user)) -> tasks.Task:
    task, work = await run_in_threadpool(_resume, owner, task_id, attachment=payload.attachment if payload else None)
    return _launch(owner, task, work)


async def _stop(owner: str, task_id: str, state: str, message: str) -> tasks.Task:
    job = _jobs.get(task_id)
    if await run_in_threadpool(_update, owner, task_id, state, message) and job is not None:
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
    return await run_in_threadpool(tasks.get_task, task_id, owner)


@router.post("/{task_id}/pause", response_model_exclude_none=True)
async def pause(task_id: str, x_expected_account: str = Header(), owner: str = Depends(require_user)) -> tasks.Task:
    return await _stop(owner, task_id, "paused", "已暂停，已完成的分段和章节会保留。")


@router.post("/{task_id}/cancel", response_model_exclude_none=True)
async def cancel(task_id: str, x_expected_account: str = Header(), owner: str = Depends(require_user)) -> tasks.Task:
    return await _stop(owner, task_id, "cancelled", "任务已停止")
