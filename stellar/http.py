"""Bounded requests for public catalogue APIs."""
from __future__ import annotations

import asyncio
import time

import aiohttp


class ServiceError(Exception):
    pass


class JsonService:
    def __init__(self, session: aiohttp.ClientSession, name: str, spacing: float = 2.1) -> None:
        self.session = session
        self.name = name
        self.spacing = spacing
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def request(self, method: str, url: str, *, missing_ok: bool = False, **kwargs):
        for attempt in range(2):
            async with self._lock:
                delay = self._next - time.monotonic()
                if delay > 8:
                    break
                await asyncio.sleep(max(0, delay))
                self._next = time.monotonic() + self.spacing
                try:
                    async with self.session.request(method, url, allow_redirects=False, **kwargs) as response:
                        if response.status == 429:
                            retry = response.headers.get("Retry-After", "")
                            seconds = int(retry) if retry.isascii() and retry.isdecimal() else 60
                            self._next = time.monotonic() + max(1, seconds)
                            continue
                        if response.status == 404 and missing_ok:
                            return None
                        if response.status != 200:
                            raise ServiceError(f"{self.name} mengembalikan HTTP {response.status}.")
                        return await response.json()
                except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
                    raise ServiceError(f"{self.name} gagal dihubungi.") from exc
        raise ServiceError(f"{self.name} sedang membatasi permintaan. Coba lagi nanti.")
