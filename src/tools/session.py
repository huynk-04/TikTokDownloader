from asyncio import Lock
from collections import OrderedDict
from dataclasses import dataclass
from re import compile as re_compile
from time import monotonic
from typing import TYPE_CHECKING, Union

from curl_cffi.requests import AsyncSession, Session

from ..custom import IMPERSONATE, TIMEOUT, USERAGENT
from ..tools import DownloaderError
from .capture import capture_error_params
from .retry import Retry

if TYPE_CHECKING:
    from ..record import BaseLogger, LoggerManager
    from ..testers import Logger

__all__ = [
    "ProxySessionPool",
    "create_client",
    "get_shared_proxy_pool",
    "mask_proxy_url",
    "request_params",
]

_PROXY_AUTH_PATTERN = re_compile(r"(://)([^/@\s]+)@")


def mask_proxy_url(proxy: str | None) -> str:
    """Mask user credentials in a proxy URL before logging."""
    if not proxy:
        return ""
    return _PROXY_AUTH_PATTERN.sub(r"\1***:***@", proxy)


@dataclass
class _PoolEntry:
    session: AsyncSession
    last_used: float


class ProxySessionPool:
    """Async LRU/TTL pool of curl_cffi AsyncSession instances keyed by (proxy, impersonate)."""

    def __init__(
        self,
        max_size: int = 64,
        idle_ttl: float = 300.0,
        timeout: int = TIMEOUT,
    ) -> None:
        self.max_size = max(1, max_size)
        self.idle_ttl = max(0.0, idle_ttl)
        self.timeout = timeout
        self._entries: OrderedDict[tuple[str, str], _PoolEntry] = OrderedDict()
        self._lock = Lock()

    async def acquire(
        self,
        proxy: str,
        impersonate: str = IMPERSONATE,
        timeout: int | None = None,
    ) -> AsyncSession:
        """Return a cached AsyncSession for (proxy, impersonate), creating one if needed."""
        key = (proxy, impersonate)
        now = monotonic()
        to_close: list[AsyncSession] = []

        async with self._lock:
            if self.idle_ttl > 0:
                expired = [
                    k
                    for k, entry in self._entries.items()
                    if (now - entry.last_used) >= self.idle_ttl
                ]
                for k in expired:
                    to_close.append(self._entries.pop(k).session)

            if entry := self._entries.get(key):
                entry.last_used = now
                self._entries.move_to_end(key)
                session = entry.session
            else:
                while len(self._entries) >= self.max_size:
                    _, evicted = self._entries.popitem(last=False)
                    to_close.append(evicted.session)
                session = create_client(
                    timeout=timeout or self.timeout,
                    proxy=proxy,
                    impersonate=impersonate,
                )
                self._entries[key] = _PoolEntry(session=session, last_used=now)

        await self._close_sessions(to_close)
        return session

    async def invalidate(
        self,
        proxy: str,
        impersonate: str | None = None,
    ) -> int:
        """Close and remove cached session(s) matching proxy (and optionally impersonate)."""
        to_close: list[AsyncSession] = []
        async with self._lock:
            if impersonate is not None:
                if entry := self._entries.pop((proxy, impersonate), None):
                    to_close.append(entry.session)
            else:
                matched = [k for k in self._entries if k[0] == proxy]
                for k in matched:
                    to_close.append(self._entries.pop(k).session)

        await self._close_sessions(to_close)
        return len(to_close)

    async def close_all(self) -> None:
        """Close all pooled sessions."""
        async with self._lock:
            to_close = [entry.session for entry in self._entries.values()]
            self._entries.clear()
        await self._close_sessions(to_close)

    def size(self) -> int:
        return len(self._entries)

    @staticmethod
    async def _close_sessions(sessions: list[AsyncSession]) -> None:
        for session in sessions:
            try:
                await session.close()
            except Exception:
                pass


_SHARED_PROXY_POOL: ProxySessionPool | None = None


def get_shared_proxy_pool(timeout: int = TIMEOUT) -> ProxySessionPool:
    """Return a process-wide fallback ProxySessionPool."""
    global _SHARED_PROXY_POOL
    if _SHARED_PROXY_POOL is None:
        _SHARED_PROXY_POOL = ProxySessionPool(timeout=timeout)
    return _SHARED_PROXY_POOL


def create_client(
    timeout=TIMEOUT,
    headers: dict | None = None,
    proxy: str | None = None,
    impersonate=IMPERSONATE,
    *args,
    **kwargs,
) -> AsyncSession:
    return AsyncSession(
        headers=headers,
        timeout=timeout,
        allow_redirects=True,
        verify=False,
        proxy=proxy,
        impersonate=impersonate,
        *args,
        **kwargs,
    )


async def request_params(
    logger: Union[
        "BaseLogger",
        "LoggerManager",
        "Logger",
    ],
    url: str,
    method: str = "POST",
    params: dict | str = "",
    data: dict | str = "",
    useragent=USERAGENT,
    timeout=TIMEOUT,
    headers: dict | None = None,
    resp="headers",
    proxy: str | None = None,
    impersonate=IMPERSONATE,
    **kwargs,
):
    with Session(
        headers=headers
        or {
            "Content-Type": "application/json; charset=utf-8",
            # "Referer": "https://www.douyin.com/"
        },
        allow_redirects=True,
        timeout=timeout,
        verify=False,
        proxy=proxy,
        impersonate=impersonate,
    ) as client:
        return await request(
            logger,
            client,
            method,
            url,
            resp,
            params=params,
            data=data,
            **kwargs,
        )


@Retry.retry_lite
@capture_error_params
async def request(
    logger: Union[
        "BaseLogger",
        "LoggerManager",
        "Logger",
    ],
    client: Session,
    method: str,
    url: str,
    resp="json",
    **kwargs,
):
    response = client.request(method, url, **kwargs)
    response.raise_for_status()
    match resp:
        case "headers":
            return response.headers
        case "text":
            return response.text
        case "content":
            return response.content
        case "json":
            return response.json()
        case "url":
            return str(response.url)
        case "response":
            return response
        case _:
            raise DownloaderError