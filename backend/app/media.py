"""Dispatch validated sources without ever treating a local identifier as a network URL."""

from app import bilibili, local_media, platforms


def local(url: str) -> bool:
    return url.startswith("local-media://")


def validate_url(url: str) -> str:
    return local_media.validate_url(url) if local(url) else platforms.validate_url(url)


def resolved(url: str, *, public_only: bool = False) -> str:
    normalized = platforms.validate_url(url) if public_only else validate_url(url)
    if normalized.startswith(("https://b23.tv/", "https://xhslink.com/", "https://v.douyin.com/",
                              "https://www.bilibili.com/video/av")):
        raise ValueError("Expected a canonical video link")
    return normalized


async def resolve(owner: str, url: str, source: str, ranges: bilibili.Ranges) -> bilibili.Video:
    if local(url):
        return await local_media.resolve(url, owner=owner, source=source, ranges=ranges)
    if source == "auto" and not ranges:
        return await platforms.resolve(url)
    return await platforms.resolve(url, source=source, ranges=ranges)
