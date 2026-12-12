"""Temporary local-only boundary; this is not authentication."""

from ipaddress import ip_address
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute


class PrivateInputRoute(APIRoute):
    """Do not echo rejected private inputs such as video URLs and prompts."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                result = await handler(request)
            except RequestValidationError:
                raise HTTPException(422, "请检查账号、输入内容和生成参数。") from None
            result.headers["Cache-Control"] = "no-store"
            return result

        return handle


def _is_local_host(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _local_authority(value: str, *, origin: bool = False) -> bool:
    try:
        parsed = urlsplit(value if origin else f"//{value}")
        parsed.port
        return (
            (not origin or parsed.scheme in {"http", "https"})
            and parsed.username is None
            and parsed.password is None
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
            and _is_local_host(parsed.hostname)
        )
    except ValueError:
        return False


def require_local_request(request: Request) -> None:
    """Reject non-local hosts, clients, and browser origins.

    Do not treat this as an authorization boundary behind a reverse proxy.
    """
    origin = request.headers.get("origin")
    if (
        request.client is None
        or not _is_local_host(request.client.host)
        or not _local_authority(request.headers.get("host", ""))
        or (origin is not None and not _local_authority(origin, origin=True))
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Local access only")
