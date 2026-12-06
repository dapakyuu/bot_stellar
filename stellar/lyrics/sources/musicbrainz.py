"""MusicBrainz recording search, used by Smart Search to fix song metadata."""
from __future__ import annotations

import asyncio
import time

import aiohttp

from .http import get_json

API = "https://musicbrainz.org/ws/2/recording/"
DELAY = 1.1  # MusicBrainz allows one request per second


class MusicBrainz:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def recordings(self, query: str, limit: int = 5) -> list[tuple[str, str, float]]:
        """(title, artist, duration seconds) best first."""
        async with self._lock:
            wait = DELAY - (time.monotonic() - self._last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()
            data = await get_json(self.session, API, {"query": query, "limit": limit, "fmt": "json"})
        candidates = []
        for rec in (data.get("recordings") if isinstance(data, dict) else None) or []:
            title = (rec.get("title") or "").strip()
            artist = ", ".join(c["artist"].get("name", "") for c in rec.get("artist-credit") or []
                               if isinstance(c, dict) and isinstance(c.get("artist"), dict)).strip()
            if title:
                length = (rec.get("length") or 0) / 1000
                candidates.append((int(rec.get("score") or 0), title, artist, length))
        candidates.sort(key=lambda c: c[0], reverse=True)
        return [(title, artist, length) for _, title, artist, length in candidates]
