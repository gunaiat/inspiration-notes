"""Small, bounded stage summaries. No prompts, credentials, signed URLs or user text."""

import json
import sqlite3
from time import time
from typing import Literal

from pydantic import BaseModel


class Stage(BaseModel):
    stage: Literal["resolve", "download", "split", "transcribe", "write", "merge", "save"]
    seconds: int
    done: int | None = None
    total: int | None = None


def ensure(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS video_activity (
            task_id TEXT PRIMARY KEY REFERENCES video_progress(task_id) ON DELETE CASCADE,
            history TEXT NOT NULL, started REAL, asr_model TEXT
        )"""
    )


def record(db: sqlite3.Connection, task: str, stage: str | None, *, done: int | None = None,
           total: int | None = None, asr_model: str | None = None) -> None:
    row = db.execute("SELECT history,started FROM video_activity WHERE task_id=?", (task,)).fetchone()
    history = json.loads(row[0]) if row else {}
    now = time()
    if history and row[1] is not None:
        previous = history[next(reversed(history))]
        previous["seconds"] += max(0, now - row[1])
    if stage:
        # A resumed stage appears last. Count active time across attempts, excluding pauses.
        current = history.pop(stage, {"seconds": 0})
        if done is not None:
            current.update(done=done, total=total)
        history[stage] = current
    if history:
        db.execute(
            """INSERT INTO video_activity(task_id,history,started,asr_model) VALUES(?,?,?,?)
               ON CONFLICT(task_id) DO UPDATE SET history=excluded.history, started=excluded.started,
                   asr_model=coalesce(excluded.asr_model,video_activity.asr_model)""",
            (task, json.dumps(history), now if stage else None, asr_model),
        )


def stages(row: sqlite3.Row) -> list[Stage]:
    history = json.loads(row["history"])
    if row["started"] is not None:
        history[next(reversed(history))]["seconds"] += max(0, time() - row["started"])
    for name, count in (("transcribe", "completed_asr"), ("write", "completed_chapters")):
        if name in history and history[name].get("total"):
            history[name]["done"] = min(row[count], history[name]["total"])
    return [Stage(stage=name, **{**item, "seconds": int(item["seconds"])}) for name, item in history.items()]


def failure(message: str, stage: str) -> str:
    """Classify only the worker's public, sanitized errors, including pre-upgrade tasks."""
    for category, terms in (
        ("interrupted", ("重启", "中断")),
        ("quota", ("额度", "请求受限", "调用上限", "余额")),
        ("settings", ("配置", "密钥", "API Key", "鉴权", "账号已停用")),
        ("network", ("网络", "连接", "超时", "暂时无法访问")),
        ("media", ("字幕", "音轨", "时长", "视频链接", "没有识别到", "无有效语音", "本地文件")),
    ):
        if any(term in message for term in terms):
            return category
    return {"resolve": "source", "download": "source", "split": "media",
            "transcribe": "speech", "write": "model", "merge": "model", "save": "save"}.get(stage, "unknown")
