"""LRCLIB (https://lrclib.net): free text search, field search and exact lookup."""
from __future__ import annotations

from typing import Optional

import aiohttp

from ..models import LyricResult, num
from .http import get_json

API = "https://lrclib.net/api"


def _normalize(item: dict) -> LyricResult:
    return LyricResult(
        track_name=item.get("trackName") or "",
        artist_name=item.get("artistName") or "",
        album_name=item.get("albumName") or "",
        duration=num(item.get("duration")),
        instrumental=bool(item.get("instrumental")),
        plain=item.get("plainLyrics") or "",
        synced=item.get("syncedLyrics") or "",
        source="LRCLIB",
    )


def _list(data) -> list[LyricResult]:
    if not isinstance(data, list):
        return []
    results = [_normalize(i) for i in data if isinstance(i, dict)]
    return [r for r in results if r.track_name or r.plain or r.synced]


async def search(session: aiohttp.ClientSession, query: str) -> list[LyricResult]:
    if not query.strip():
        return []
    return _list(await get_json(session, f"{API}/search", {"q": query.strip()}))


async def search_fields(session: aiohttp.ClientSession, title: str, artist: str = "") -> list[LyricResult]:
    params = {"track_name": title}
    if artist:
        params["artist_name"] = artist
    return _list(await get_json(session, f"{API}/search", params))


async def get_exact(session: aiohttp.ClientSession, title: str, artist: str,
                    duration: Optional[float]) -> Optional[LyricResult]:
    """Exact signature match; LRCLIB allows ±2 s on duration."""
    if not (title and artist and duration):
        return None
    data = await get_json(session, f"{API}/get",
                          {"track_name": title, "artist_name": artist, "duration": int(duration)},
                          allow_404=True)
    return _normalize(data) if isinstance(data, dict) and data.get("id") else None
