"""Time selections and account-private terminology corrections."""

from contextlib import closing
import json
import re
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import bilibili
from app.database import connect

Second = Annotated[int, Field(strict=True, ge=0, le=359999)]
Ranges = tuple[tuple[Second, Second], ...]
_CUE = re.compile(r"^(\[\d\d:\d\d:\d\d\])", re.M)


def substitutions(text: str) -> dict[str, str]:
    result = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        old, _, new = line.partition("=")
        old, new = old.strip(), new.strip()
        if (not 1 <= len(old) <= 60 or not 1 <= len(new) <= 60 or old in result
                or any(c in old + new for c in "[]=\0") or len(result) >= 50):
            raise ValueError("Invalid terminology pair")
        result[old] = new
    return result


class Glossary(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    glossary: str = Field(default="", max_length=3000, repr=False)

    @field_validator("glossary")
    @classmethod
    def validate_terms(cls, value: str) -> str:
        substitutions(value)
        return value.strip()


class Dictionary(Glossary):
    revision: int = Field(ge=0)


def dictionary(owner: str, update: Dictionary | None = None) -> Dictionary:
    with closing(connect()) as db, db:
        if update:
            db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS user_glossaries(
                   owner_id TEXT PRIMARY KEY REFERENCES auth_users(id) ON DELETE CASCADE,
                   glossary TEXT NOT NULL, revision INTEGER NOT NULL)""")
        row = db.execute("SELECT glossary,revision FROM user_glossaries WHERE owner_id=?", (owner,)).fetchone()
        current = Dictionary(**dict(row)) if row else Dictionary(revision=0)
        if not update:
            return current
        if current.revision != update.revision:
            raise HTTPException(409, "Dictionary changed")
        db.execute("""INSERT INTO user_glossaries VALUES (?,?,?)
                      ON CONFLICT(owner_id) DO UPDATE SET glossary=excluded.glossary, revision=excluded.revision""",
                   (owner, update.glossary, update.revision + 1))
        return Dictionary(glossary=update.glossary, revision=update.revision + 1)


def correct(text: str, glossary: str) -> str:
    """Replace literally, longest match first and only once, without touching cue markers."""
    rules = substitutions(glossary)
    if not rules:
        return text
    pattern = re.compile("|".join(map(re.escape, sorted(rules, key=len, reverse=True))))
    # Bound expansion even for a one-character substitution repeated in a long transcript.
    length = len(text)

    def replace(match: re.Match) -> str:
        nonlocal length
        new = rules[match[0]]
        length += len(new) - len(match[0])
        if length > bilibili.MAX_TRANSCRIPT_CHARS:
            raise bilibili.VideoError("术语替换后原文过长，请缩小时间范围或调整词典。")
        return new

    return "".join(part if i % 2 else pattern.sub(replace, part) for i, part in enumerate(_CUE.split(text)))


class Selection(Glossary):
    source_mode: str = Field(default="auto", pattern=r"^(auto|asr|[0-9a-f]{16})$")
    ranges: Ranges = Field(default=(), max_length=10, strict=False)

    @field_validator("ranges", mode="before")
    @classmethod
    def pairs(cls, value):
        if isinstance(value, list):
            return tuple(tuple(pair) if isinstance(pair, list) else pair for pair in value)
        return value

    @model_validator(mode="after")
    def check_ranges(self):
        last = total = 0
        for start, end in self.ranges:
            total += end - start
            if start < last or end <= start or total > 7200:
                raise ValueError("Invalid time selection")
            last = end
        return self

    @property
    def selection(self) -> str:
        return json.dumps(self.ranges, separators=(",", ":")) if self.ranges else ""

    @property
    def variant(self) -> str:
        # Existing whole-video cache keys must not change.
        return "" if self.source_mode == "auto" and not self.ranges else "#" + self.source_mode + self.selection
