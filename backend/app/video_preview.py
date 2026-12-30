"""Private video previews without downloading media or spending generation quota."""

from contextlib import closing
import re
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from app import bilibili, local_media, media, note_sources, notes, platforms, user_models, video_cache, video_jobs
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request
from app.video_selection import Dictionary, Selection, dictionary

router = APIRouter(
    prefix="/api/tasks", tags=["video"], dependencies=[Depends(require_local_request)], route_class=PrivateInputRoute
)


class PreviewInput(video_jobs.VideoInput):
    # Metadata is useful before a template has been selected.
    template_id: str = Field(default="", pattern=r"^[a-zA-Z0-9_-]{0,64}$")
    note_type: str = Field(default="", max_length=60)
    template: str = Field(default="", max_length=20_000, repr=False)

    @field_validator("url", mode="before")
    @classmethod
    def bare_id(cls, value: object) -> object:
        if isinstance(value, str) and re.fullmatch(r"BV[a-zA-Z0-9]{10}|av[1-9][0-9]{0,19}", value.strip()):
            return f"https://www.bilibili.com/video/{value.strip()}/"
        return value


class ExistingNote(BaseModel):
    id: str
    title: str
    updated_at: str
    model: str | None
    template_id: str


class Preview(BaseModel):
    url: str
    title: str
    author: str
    cover: str
    part: int
    duration: int
    parts: tuple[bilibili.Part, ...]
    notes: list[ExistingNote]
    cache: Literal["full", "source", "none"]
    cache_model: str | None
    offline: bool


# Cache only public display fields, never notes, templates or signed media links.
# Short links without an explicit part may still redirect to a non-default part.
_recent: dict[str, tuple[float, bilibili.Metadata, int]] = {}


def _part(url: str) -> int:
    return int(url.partition("?p=")[2] or "1")


async def _metadata(url: str) -> tuple[bilibili.Metadata, bilibili.Part]:
    # Only Bilibili uses query parameters solely to select a part.
    multipart = platforms.platform(url) == "bilibili"
    explicit_part = multipart and not url.startswith("https://b23.tv/")
    key = url.partition("?")[0] if explicit_part else url
    hit = _recent.get(key)
    if hit and hit[0] > monotonic():
        _, info, selected = hit
        if explicit_part:
            selected = _part(url)
    else:
        info, selected = await platforms.metadata(url)
        if len(info.parts) <= 1000:
            entry = monotonic() + 120, info, selected
            canonical = info.parts[0].url
            _recent[key] = _recent[canonical.partition("?")[0] if multipart else canonical] = entry
            if info.av_url:
                _recent[info.av_url] = entry
            while len(_recent) > 32:
                _recent.pop(next(iter(_recent)))
    for page in info.parts:
        if page.part == selected:
            return info, page
    raise bilibili.VideoError("未找到指定的分 P，请检查视频链接中的 p 参数。")


def _existing(owner: str, url: str, av_url: str) -> tuple[list[ExistingNote], bilibili.Part | None]:
    """Include old notes whose task was deleted, with the same precedence as the reader."""
    number = _part(url)
    # The original reader accepted both AV and BV links, with or without a trailing slash.
    variants = {url}
    bases = (url.partition("?")[0], av_url) if url.startswith("https://www.bilibili.com/") else ()
    for base in bases:
        if base:
            for path in (base, base.rstrip("/")):
                if number == 1:
                    variants.add(path)
                variants.add(f"{path}?p={number}")
    existing = []
    fallback = None
    with closing(notes._connect()) as db, db:
        note_sources._ensure_table(db)
        rows = db.execute(
            f"""WITH linked AS (
                    SELECT note_id, url, title, template_id FROM tasks
                    WHERE owner_id=? AND note_id IS NOT NULL GROUP BY note_id
                )
                SELECT n.id, n.title, n.updated_at, n.model, coalesce(s.template_id, t.template_id, '') template_id,
                       coalesce(s.title, t.title, n.title) video_title, s.duration,
                       CASE WHEN s.url IS NULL AND t.url IS NULL THEN substr(n.content,1,100) END first_line
                FROM notes n
                LEFT JOIN note_sources s ON s.note_id=n.id AND s.owner_id=n.owner_id
                LEFT JOIN linked t ON t.note_id=n.id AND s.note_id IS NULL
                WHERE n.owner_id=? AND (coalesce(s.url, t.url) IN ({','.join('?' for _ in variants)})
                    OR (s.url IS NULL AND t.url IS NULL AND n.content LIKE '视频来源：<%'))
                ORDER BY n.updated_at DESC, n.id DESC""",
            (owner, owner, *variants),
        )
        for row in rows:
            if row["first_line"] is not None:
                match = note_sources._SOURCE_LINE.match(row["first_line"])
                if not match or match[1] not in variants:
                    continue
            existing.append(ExistingNote(**dict(row)))
            if not fallback or not fallback.duration:
                fallback = bilibili.Part(number, row["video_title"], row["duration"] or 0, url)
    return existing, fallback


def _preview(
    owner: str, url: str, preset: str | None, info: bilibili.Metadata | None, page: bilibili.Part | None,
    options: Selection | None = None,
) -> Preview | None:
    # Re-evaluate account and cache data on every preview, even when metadata is still fresh.
    cached = video_cache.matching(url, preset, options or Selection()) if preset else None
    if cached and not page:
        src = cached.source
        page = bilibili.Part(_part(src.url), src.title, src.duration, src.url)
    matches, fallback = _existing(owner, page.url if page else url, info.av_url if info else "")
    page = page or fallback
    if not page:
        return None
    author, cover = (info.author, info.cover) if info else ("", "")
    if not info and matches:
        saved = note_sources.get(owner, matches[0].id, include_transcript=False)
        if saved and saved.provenance:
            author, cover = saved.provenance.author, saved.provenance.cover
    return Preview(
        url=page.url, title=info.title if info else page.title, author=author,
        cover=cover, part=page.part, duration=page.duration,
        parts=info.parts if info else (page,), notes=matches,
        cache="full" if cached and cached.model and cached.markdown else "source" if cached else "none",
        cache_model=cached.model if cached else None, offline=info is None,
    )


@router.post("/preview")
async def preview(
    payload: PreviewInput, x_expected_account: str = Header(), owner: str = Depends(require_user),
    x_expected_model_version: Annotated[int, Header(ge=0)] = 0,
) -> Preview:
    config, recognizer = await run_in_threadpool(
        user_models.video_configuration, owner, payload.model_mode, expected_version=x_expected_model_version,
    )
    preset = video_jobs.preset_for(payload, config, recognizer) if payload.template and payload.note_type else None
    try:
        if media.local(payload.url):
            info, _ = await local_media.metadata(payload.url, owner=owner)
            page = info.parts[0]
        else:
            info, page = await _metadata(payload.url)
    except bilibili.VideoError as exc:
        if media.local(payload.url):
            raise HTTPException(422, str(exc)) from None
        local = await run_in_threadpool(_preview, owner, payload.url, preset, None, None, payload)
        if local and (local.notes or isinstance(exc, bilibili.ConnectionFailure)):
            return local
        raise HTTPException(422, str(exc)) from None
    return await run_in_threadpool(_preview, owner, page.url, preset, info, page, payload)


class TrackRequest(Selection):
    model_config = ConfigDict(extra="forbid", strict=True)
    url: str = Field(min_length=1, max_length=2048)

    @field_validator("url")
    @classmethod
    def canonical(cls, value: str) -> str:
        return media.validate_url(value)


class InspectionRequest(TrackRequest):
    preferred_only: bool = False
    refresh: bool = False


# Bound public samples separately from metadata. Never retain local files, saved
# transcripts or exception tracebacks (which may reference signed media URLs).
_inspections: dict[tuple[str, str, bilibili.Ranges, bool], tuple[float, bilibili.Inspection]] = {}


async def _public_inspection(owner: str, payload: InspectionRequest) -> bilibili.Inspection:
    key = owner, payload.url, payload.ranges, payload.preferred_only
    hit = _inspections.get(key)
    if hit and not payload.refresh and hit[0] > monotonic():
        return hit[1]
    _inspections.pop(key, None)
    result = await platforms.inspect_sources(
        payload.url, ranges=payload.ranges, preferred_only=payload.preferred_only,
    )
    if result.failure is None and (result.tracks or result.audio == "available"):
        _inspections[key] = monotonic() + 60, result
        while len(_inspections) > 128:
            _inspections.pop(next(iter(_inspections)))
    return result


def _saved_tracks(owner: str, options: TrackRequest) -> list[dict]:
    base = options.url.removesuffix("?p=1")
    alias = base if "?" in base else base + "?p=1"
    with closing(notes._connect()) as db, db:
        note_sources._ensure_table(db)
        rows = db.execute(
            """SELECT s.note_id, n.title, s.kind, s.version, s.transcript
               FROM note_sources s JOIN notes n ON n.id=s.note_id AND n.owner_id=s.owner_id
               WHERE s.owner_id=? AND s.url IN (?,?) AND s.selection='' AND s.transcript!=''
               AND (?=0 OR (s.duration>=? AND (s.kind!='asr' OR s.precise=1)))
               ORDER BY s.version DESC, n.updated_at DESC LIMIT 12""",
            (owner, base, alias, bool(options.ranges), options.ranges[-1][1] if options.ranges else 0),
        )
        return [dict(note_id=row["note_id"], title=row["title"], kind=row["kind"], version=row["version"],
                     sample=sample[:420]) for row in rows
                if (sample := bilibili.slice_transcript(row["transcript"], options.ranges))]


@router.post("/tracks")
async def tracks(payload: TrackRequest, x_expected_account: str = Header(), owner: str = Depends(require_user)):
    saved = await run_in_threadpool(_saved_tracks, owner, payload)
    try:
        if media.local(payload.url):
            available = await local_media.caption_tracks(payload.url, owner=owner, ranges=payload.ranges)
        else:
            available = await platforms.caption_tracks(payload.url, ranges=payload.ranges)
    except bilibili.VideoError as exc:
        return {"tracks": [], "saved": saved, "error": str(exc)}
    return {"tracks": available, "saved": saved, "error": ""}


@router.post("/inspect")
async def inspect_sources(payload: InspectionRequest, x_expected_account: str = Header(), owner: str = Depends(require_user)):
    """Inspect candidate sources only. Audio availability is inferred from metadata, never a download."""
    # The batch planner uses only public availability and gaps in the preferred track.
    saved = [] if payload.preferred_only else await run_in_threadpool(_saved_tracks, owner, payload)
    local = media.local(payload.url)
    try:
        if local:
            result = await local_media.inspect_sources(payload.url, owner=owner, ranges=payload.ranges)
        else:
            result = await _public_inspection(owner, payload)
    except bilibili.VideoError as exc:
        result = bilibili.Inspection(failure=exc)

    error = ""
    if result.tracks:
        status = "captions"
    elif result.audio == "available":
        status = "audio"
    else:
        if isinstance(result.failure, bilibili.AccessRestricted):
            status = "restricted"
        elif result.audio == "unavailable":
            status = "unavailable"
        else:
            status = "unknown"
        error = str(result.failure) if result.failure else (
            "此范围没有可读的内置字幕，文件也没有音轨。" if local
            else "未找到可用的公开字幕或音轨，请补充本地文件或字幕。"
        )
    return dict(tracks=result.tracks, saved=saved, error=error, status=status,
                audio=result.audio, quality=result.quality)


@router.get("/glossary")
def read_glossary(x_expected_account: str = Header(), owner: str = Depends(require_user)) -> Dictionary:
    return dictionary(owner)


@router.put("/glossary")
def save_glossary(payload: Dictionary, x_expected_account: str = Header(), owner: str = Depends(require_user)) -> Dictionary:
    return dictionary(owner, payload)
