"""Stream a note's public Bilibili MP4. Never expose or persist the CDN URL."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
import re
import time
from urllib.parse import parse_qs, urlsplit
from weakref import WeakValueDictionary

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
import httpx
from starlette.types import Send

from app import bilibili, note_sources
from app.auth import require_user
from app.local_access import require_local_request

_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}
_RANGE = re.compile(r"bytes=([0-9]{0,19})-([0-9]{0,19})", re.I | re.ASCII)
_RESTRICTED = (
    "pay", "is_pay", "ugc_pay", "ugc_pay_preview", "arc_pay", "free_watch", "movie",
    "is_upower_exclusive", "is_upower_preview", "is_preview", "is_drm", "is_stein_gate",
    "area_limit", "is_area_limit", "need_login", "need_vip", "no_share", "no_embed", "no_external",
)


class _PlaybackRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except HTTPException as exc:
                # Keep even authorization errors out of the browser cache on account changes.
                exc.headers = {**(exc.headers or {}), **_HEADERS}
                raise

        return handle


router = APIRouter(
    prefix="/api/notes", tags=["notes"], dependencies=[Depends(require_local_request)], route_class=_PlaybackRoute
)


@dataclass(frozen=True, repr=False)
class _Media:
    url: str
    size: int
    expires: float


_Key = tuple[str, str, str, int]  # account, note, canonical URL, saved duration
_cache: dict[_Key, _Media] = {}
_locks: WeakValueDictionary[_Key, asyncio.Lock] = WeakValueDictionary()


def _check_access(data: dict) -> None:
    if any(data.get(k) for k in _RESTRICTED) or data.get("allow_embed", True) != 1:
        raise ValueError


async def _resolve(client: httpx.AsyncBaseTransport, url: str, saved_duration: int) -> _Media:
    if bilibili.validate_url(url) != url or url.startswith("https://b23.tv/"):
        raise ValueError
    view, cid, duration, _, _ = await bilibili.resolve_part(client, url)
    rights = view["rights"]
    if (
        rights.get("no_share") != 0 or view.get("state", 0) != 0
        or view.get("redirect_url") or saved_duration not in (0, duration)
    ):
        raise ValueError
    _check_access(view)
    _check_access(rights)
    data = await bilibili._api(
        client, "player/playurl", bvid=view["bvid"], cid=cid, platform="html5", qn=16, fnval=1,
    )
    _check_access(data)
    if data.get("cid", cid) != cid or data.get("format") != "mp4" or data.get("dash"):
        raise ValueError
    [part] = data["durl"]
    _check_access(part)
    if part.get("order", 1) != 1:
        raise ValueError
    # Both lengths are in milliseconds. The view endpoint rounds to whole seconds.
    for length in (data["timelength"], part["length"]):
        if type(length) is not int or length <= 0 or abs(length - duration * 1000) > 1000:
            raise ValueError
    size, target = part["size"], part["url"]
    if type(size) is not int or not 0 < size <= 2 * 1024**3:
        raise ValueError
    if not bilibili.is_audio_url(target) or len(target) > 16384:
        raise ValueError
    parsed = urlsplit(target)
    if not parsed.path.lower().endswith(".mp4"):
        raise ValueError
    expires = time.time() + 300
    query = parse_qs(parsed.query, keep_blank_values=True)
    if "deadline" in query:
        [deadline] = query["deadline"]
        expires = min(expires, int(deadline) - 10)
        if expires <= time.time():
            raise ValueError
    return _Media(target, size, expires)


async def _media(client: httpx.AsyncBaseTransport, key: _Key) -> _Media:
    # A browser can probe the beginning and end of the same file concurrently.
    async with _locks.setdefault(key, asyncio.Lock()):
        now = time.time()
        for stale in [k for k, item in _cache.items() if item.expires <= now]:
            del _cache[stale]
        if key in _cache:
            return _cache[key]
        media = await _resolve(client, key[2], key[3])
        if len(_cache) >= 64:
            _cache.pop(next(iter(_cache)))
        _cache[key] = media
        return media


async def _body(response: httpx.Response, remaining: int):
    try:
        async for chunk in response.aiter_bytes():
            remaining -= len(chunk)
            if remaining < 0:
                break
            yield chunk
            if not remaining:
                return
    except (httpx.HTTPError, OSError):
        pass
    # Headers have already been sent. Abort without logging the upstream exception or URL.
    raise RuntimeError("Incomplete video stream")


class _Playback(StreamingResponse):
    def __init__(self, key: _Key, byte_range: re.Match | None):
        super().__init__((), headers={**_HEADERS, "Accept-Ranges": "bytes"})
        self.key = key
        self.byte_range = byte_range

    async def _prepare(self, resources: AsyncExitStack, *, max_bytes: int | None = None) -> None:
        client = await resources.enter_async_context(httpx.AsyncHTTPTransport(trust_env=False))
        media = await _media(client, self.key)
        if max_bytes is not None and media.size > max_bytes:
            raise HTTPException(413, "Video too large")
        start, end = 0, media.size - 1
        # Never forward browser headers, cookies, or a synthetic Referer to the CDN.
        headers = {"User-Agent": bilibili.HEADERS["User-Agent"], "Accept-Encoding": "identity"}
        if self.byte_range:
            first, last = self.byte_range.groups()
            start = int(first) if first else max(0, media.size - int(last))
            if first and last:
                end = min(end, int(last))
            if start > end:
                self.status_code = 416
                self.headers["Content-Range"] = f"bytes */{media.size}"
                return
            headers["Range"] = f"bytes={start}-{end}"
        request = httpx.Request(
            "GET", media.url, headers=headers, extensions={"timeout": httpx.Timeout(15, connect=5).as_dict()},
        )
        upstream = await client.handle_async_request(request)
        resources.push_async_callback(upstream.aclose)
        if (
            upstream.status_code == 416 and self.byte_range
            and upstream.headers.get("content-range") == f"bytes */{media.size}"
        ):
            self.status_code = 416
            self.headers["Content-Range"] = f"bytes */{media.size}"
            return
        expected = f"bytes {start}-{end}/{media.size}" if self.byte_range else None
        length = end - start + 1
        if (
            upstream.status_code != (206 if self.byte_range else 200)
            or upstream.headers.get("content-range") != expected
            or upstream.headers.get("content-length") != str(length)
            or upstream.headers.get("content-encoding", "identity").lower() != "identity"
            or upstream.headers.get("content-type", "").partition(";")[0].strip().lower() != "video/mp4"
            or "transfer-encoding" in upstream.headers
        ):
            if _cache.get(self.key) is media:
                _cache.pop(self.key)
            raise ValueError
        self.status_code = upstream.status_code
        self.headers.update({"Content-Type": "video/mp4", "Content-Length": str(length)})
        if expected:
            self.headers["Content-Range"] = expected
        self.body_iterator = _body(upstream, length)

    async def stream_response(self, send: Send) -> None:
        # Starlette watches for disconnects during resolution as well as delivery.
        resources = AsyncExitStack()
        try:
            try:
                async with asyncio.timeout(25):
                    await self._prepare(resources)
            except (bilibili.VideoError, httpx.HTTPError, httpx.InvalidURL, OSError,
                    ValueError, KeyError, TypeError, AttributeError, RecursionError):
                self.status_code = 502
            await super().stream_response(send)
        finally:
            with anyio.CancelScope(shield=True):
                await resources.aclose()


@asynccontextmanager
async def public_video(owner_id: str, note_id: str, source: note_sources.Source, *, max_bytes: int):
    """Read the same validated MP4 for local frame analysis, without exposing its URL."""
    async with AsyncExitStack() as resources:
        response = _Playback((owner_id, note_id, source.url, source.duration), None)
        await response._prepare(resources, max_bytes=max_bytes)
        yield response.body_iterator


@router.get("/{note_id}/playback", response_class=StreamingResponse)
def playback(note_id: str, request: Request, owner_id: str = Depends(require_user)) -> Response:
    if request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
        raise HTTPException(403, "Same origin only")
    source = note_sources.get(owner_id, note_id, include_transcript=False)
    if not source:
        raise HTTPException(404, "Note not found")
    ranges = request.headers.getlist("range")
    byte_range = None
    if ranges:
        byte_range = _RANGE.fullmatch(ranges[0].strip())
        if len(ranges) != 1 or not byte_range or not any(byte_range.groups()):
            return Response(status_code=416, headers=_HEADERS)
    return _Playback((owner_id, note_id, source.url, source.duration), byte_range)
