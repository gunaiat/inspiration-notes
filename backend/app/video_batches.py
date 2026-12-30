"""Durable per-account queues that delegate actual generation and billing to video_jobs."""

import asyncio
from contextlib import closing
import sqlite3
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from app import ai_usage, bilibili, note_sources, notes, organization, tasks, timestamps, user_models
from app import media, platforms, video_cache, video_checkpoints, video_jobs, video_preview
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request


def _owner(x_expected_account: str = Header(), owner: str = Depends(require_user)) -> str:
    return owner


router = APIRouter(
    prefix="/api/video-batches", tags=["video"], dependencies=[Depends(require_local_request)], route_class=PrivateInputRoute,
)
Owner = Annotated[str, Depends(_owner)]
Version = Annotated[int, Header(alias="X-Expected-Model-Version", ge=0)]
MAX_BATCH = 100


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    url: str = Field(max_length=2048)
    title: str = Field(min_length=1, max_length=300)
    free: bool
    existing: bool

    @field_validator("url")
    @classmethod
    def canonical(cls, value: str) -> str:
        return media.resolved(value, public_only=True).removesuffix("?p=1")


class BatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    options: video_jobs.VideoInput
    items: list[Item] = Field(min_length=1, max_length=MAX_BATCH)
    folder_id: str | None = Field(default=None, min_length=1, max_length=64)


def _catalog(
    db: sqlite3.Connection, owner: str, urls: list[str], preset: str | None,
) -> tuple[set[str], set[str], set[str]]:
    # Only compare source URLs and existence. Never read another user's notes or load cached transcripts.
    note_sources._ensure_table(db)
    wanted = set(urls)
    present = set()
    for row in db.execute(
        """SELECT coalesce(s.url, t.url) url,
                  CASE WHEN s.url IS NULL AND t.url IS NULL THEN substr(n.content, 1, 100) END prefix
           FROM notes n LEFT JOIN note_sources s ON n.id=s.note_id AND n.owner_id=s.owner_id
           LEFT JOIN tasks t ON n.id=t.note_id AND n.owner_id=t.owner_id AND s.note_id IS NULL
           WHERE n.owner_id=? AND coalesce(s.selection,'')=''""", (owner,),
    ):
        url = row["url"]
        if not url:
            match = note_sources._SOURCE_LINE.match(row["prefix"] or "")
            if not match:
                continue
            url = match[1]
        try:
            normalized = platforms.validate_url(url).removesuffix("?p=1")
        except ValueError:
            continue
        if normalized in wanted:
            present.add(normalized)
    cached = set()
    sources = set()
    if preset:
        video_cache._ensure(db)
        for i in range(0, len(urls), 200):
            chunk = urls[i:i + 200]
            for row in db.execute(
                f"""SELECT s.url, r.url AS complete FROM system_video_sources s
                    LEFT JOIN system_video_results r ON r.url=s.url AND r.preset=? AND r.model!='' AND r.markdown!=''
                    WHERE s.url IN ({','.join('?' for _ in chunk)})""",
                (preset, *chunk),
            ):
                (cached if row["complete"] else sources).add(row["url"])
    return present, cached, sources


def _plan(owner: str, info: bilibili.Metadata, selected: int, preset: str | None) -> list[dict]:
    with closing(notes._connect()) as db, db:
        urls = [part.url for part in info.parts]
        aliases = [info.av_url + (f"?p={p.part}" if p.part != 1 else "") for p in info.parts] if info.av_url else []
        present, cached, sources = _catalog(db, owner, urls + aliases, preset)
    return [
        dict(url=part.url, part=part.part, duration=part.duration, selected=selected == part.part,
             title=(info.title if len(info.parts) == 1 else f"{info.title} · P{part.part} {part.title}")[:300],
             existing=part.url in present or bool(aliases and aliases[index] in present), free=part.url in cached,
             **({"source_cached": True} if part.url in sources else {}))
        for index, part in enumerate(info.parts)
    ]


@router.post("/preview")
async def preview(payload: video_jobs.VideoInput, owner: Owner, version: Version) -> list[dict]:
    if payload.source_note_id or payload.variant or payload.supplement or payload.repair_ranges or media.local(payload.url):
        raise HTTPException(422, "指定原文或区间请使用单个视频模式。")
    config, asr = await run_in_threadpool(user_models.video_configuration, owner, payload.model_mode, expected_version=version)
    preset = video_jobs.preset_for(payload, config, asr)
    try:
        info, page = await video_preview._metadata(payload.url)
    except bilibili.ConnectionFailure as exc:
        local = await run_in_threadpool(video_preview._preview, owner, payload.url, preset, None, None)
        if not local:
            raise HTTPException(422, str(exc)) from None
        try:
            url = media.resolved(local.url, public_only=True).removesuffix("?p=1")
        except ValueError:
            raise HTTPException(422, str(exc)) from None
        page = bilibili.Part(local.part, local.title, local.duration, url)
        info = bilibili.Metadata(local.title, "", "", (page,))
    except bilibili.VideoError as exc:
        raise HTTPException(422, str(exc)) from None
    return await run_in_threadpool(_plan, owner, info, page.part, preset)


def _create(owner: str, payload: BatchInput, version: int) -> str:
    urls = [item.url for item in payload.items]
    options = payload.options
    if (len(set(urls)) != len(urls) or options.source_note_id or options.cache_mode != "auto"
            or options.variant or options.supplement or options.repair_ranges or media.local(options.url)):
        raise HTTPException(422, "请去除重复的分 P，并直接使用视频链接。")
    config, asr = user_models.video_configuration(owner, options.model_mode, expected_version=version)
    preset = video_jobs.preset_for(options, config, asr)
    batch = str(uuid4())
    stamp = timestamps.now()
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        video_jobs._ensure_idle(db, owner)
        ai_usage.ensure_tables(db)
        usage = ai_usage._account(db, owner)
        if payload.folder_id and not organization.folder_exists(db, owner, payload.folder_id):
            raise HTTPException(409, "目标文件夹已不存在，请刷新后重新选择。")
        existing, cached, _ = _catalog(db, owner, urls, preset)
        if any((not i.existing and i.url in existing) or (i.free and i.url not in cached) for i in payload.items):
            raise HTTPException(409, "已有笔记或缓存状态发生变化，请重新解析后确认。")
        new = len(set(urls) - cached)
        if new and not config.api_key:
            raise HTTPException(503, "请先配置生成模型。")
        if new and usage["call_limit"] is not None and usage["calls"] + new > usage["call_limit"]:
            raise HTTPException(429, "本次生成超过剩余额度，请减少勾选数量。")
        for position, item in enumerate(payload.items):
            task_id = str(uuid4())
            free = item.url in cached
            job = options.model_copy(update={"url": item.url, "cache_mode": "only" if free else "auto"})
            request = video_jobs._Request(
                payload=job, model=config.model, base_url=config.base_url,
                asr_model=asr.model, asr_base_url=asr.base_url, personal_asr=asr.personal_asr,
            )
            db.execute(
                """INSERT INTO tasks (id, owner_id, url, status, created_at, title, note_type, template_id, model, message)
                   VALUES (?,?,?,'queued',?,?,?,?,?,'等待生成')""",
                (task_id, owner, item.url, stamp, item.title, job.note_type, job.template_id, config.model),
            )
            db.execute("INSERT INTO video_progress(task_id) VALUES(?)", (task_id,))
            db.execute(
                "INSERT INTO video_batch_items(task_id,batch_id,position,folder_id,cache_only) VALUES(?,?,?,?,?)",
                (task_id, batch, position, payload.folder_id, free),
            )
            video_checkpoints.write(db, owner, task_id, "request", request.model_dump_json())
    return batch


@router.get("")
def latest(owner: Owner) -> dict | None:
    with closing(tasks._connect()) as db:
        rows = db.execute(
            """SELECT b.batch_id,b.paused,b.cache_only,t.id,t.url,t.title,t.model,t.note_type,t.status,t.note_id,t.message
               FROM tasks t JOIN video_batch_items b ON b.task_id=t.id WHERE t.owner_id=? AND b.batch_id=(
                   SELECT batch_id FROM video_batch_items b JOIN tasks t ON t.id=b.task_id
                   WHERE t.owner_id=? ORDER BY t.created_at DESC LIMIT 1
               ) ORDER BY b.position""", (owner, owner),
        ).fetchall()
    if not rows:
        return None
    return {"id": rows[0]["batch_id"], "paused": any(row["paused"] for row in rows),
            "items": [{**{k: row[k] for k in ("id", "url", "title", "note_type", "model", "status", "note_id", "message")},
                       "free": bool(row["cache_only"])} for row in rows]}


def _next(owner: str, batch: str) -> str | None:
    with closing(tasks._connect()) as db:
        row = db.execute(
            """SELECT t.id FROM tasks t JOIN video_batch_items b ON b.task_id=t.id
               WHERE t.owner_id=? AND b.batch_id=? AND b.paused=0 AND t.status='queued'
               ORDER BY b.position LIMIT 1""", (owner, batch),
        ).fetchone()
        return row[0] if row else None


def _fail(owner: str, task_id: str, reason: str) -> None:
    with closing(tasks._connect()) as db, db:
        db.execute("UPDATE tasks SET status='failed', message=? WHERE id=? AND owner_id=? AND status='queued'",
                   (reason, task_id, owner))


_drivers: dict[str, asyncio.Task] = {}
_restart: set[str] = set()


async def _drive(owner: str, batch: str) -> None:
    while True:
        _restart.discard(batch)
        task_id = await run_in_threadpool(_next, owner, batch)
        if not task_id:
            if batch in _restart:
                continue
            return
        try:
            task, work = await run_in_threadpool(video_jobs._resume, owner, task_id, batch)
        except HTTPException as exc:
            if exc.detail == "Queue changed":
                continue
            reason = "模型已变更，请恢复原设置再重试。" if exc.detail == "Model changed" else "无法读取任务，请检查原模型和断点。"
            await run_in_threadpool(_fail, owner, task_id, reason)
            continue
        video_jobs._launch(owner, task, work)
        # Individual job cancellation is not a request to stop the whole batch.
        await asyncio.gather(video_jobs._jobs[task.id], return_exceptions=True)


def _start(owner: str, batch: str) -> None:
    previous = _drivers.get(batch)
    if previous and not previous.done():
        # A resume may race the driver's final empty read. Recheck when it leaves.
        _restart.add(batch)
        return
    worker = asyncio.create_task(_drive(owner, batch))
    _drivers[batch] = worker
    worker.add_done_callback(lambda done: _drivers.pop(batch, None) if _drivers.get(batch) is done else None)


async def stop_workers() -> None:
    workers = [task for task in _drivers.values() if task.get_loop() is asyncio.get_running_loop()]
    for worker in workers:
        worker.cancel()
    await asyncio.gather(*workers, return_exceptions=True)


@router.post("", status_code=202)
async def create(payload: BatchInput, owner: Owner, version: Version) -> dict | None:
    batch = await run_in_threadpool(_create, owner, payload, version)
    _start(owner, batch)
    return await run_in_threadpool(latest, owner)


def _control(owner: str, batch: str, action: str) -> list[str]:
    with closing(tasks._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute(
            """SELECT t.id,t.status FROM video_batch_items b JOIN tasks t ON t.id=b.task_id
               WHERE t.owner_id=? AND b.batch_id=?""", (owner, batch),
        ).fetchall()
        if not rows:
            raise HTTPException(404, "队列不存在。")
        latest_id = db.execute(
            """SELECT batch_id FROM video_batch_items b JOIN tasks t ON t.id=b.task_id
               WHERE t.owner_id=? ORDER BY t.created_at DESC LIMIT 1""", (owner,),
        ).fetchone()[0]
        if latest_id != batch:
            raise HTTPException(409, "队列已更新，请刷新后再试。")
        active = [r["id"] for r in rows if r["status"] in tasks.ACTIVE]
        if action == "retry":
            video_jobs._ensure_idle(db, owner)
            changed = db.execute(
                """UPDATE tasks SET status='queued', message='等待重试' WHERE owner_id=? AND status='failed'
                   AND id IN (SELECT task_id FROM video_batch_items WHERE batch_id=?)""", (owner, batch),
            )
            if not changed.rowcount:
                raise HTTPException(409, "没有可重试的失败任务。")
        if action == "cancel":
            db.execute(
                """UPDATE tasks SET status='cancelled', message='队列已取消' WHERE owner_id=? AND status='queued'
                   AND id IN (SELECT task_id FROM video_batch_items WHERE batch_id=?)""", (owner, batch),
            )
        db.execute("UPDATE video_batch_items SET paused=? WHERE batch_id=?", (action == "pause", batch))
        return active


@router.post("/{batch}/{action}")
async def control(batch: str, action: Literal["pause", "resume", "cancel", "retry"], owner: Owner) -> dict | None:
    active = await run_in_threadpool(_control, owner, batch, action)
    if action == "cancel":
        for task_id in active:
            await video_jobs.cancel(task_id, "", owner)
    elif action in ("resume", "retry"):
        _start(owner, batch)
    return await run_in_threadpool(latest, owner)
