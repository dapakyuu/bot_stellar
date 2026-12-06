"""SimpMusic Lyrics (https://lyrics.simpmusic.org/#/docs).

The public API answers 403 "only available to SimpMusic clients" to anything
that is not the SimpMusic app, so this source usually returns nothing. It is
kept as the last fallback and fails silently.
"""
from __future__ import annotations

from typing import Optional

import aiohttp

from ..models import LyricResult, num
from .http import get_json

API = "https://api-lyrics.simpmusic.org/v1"
SEARCH_LIMIT = 10


def _normalize(item: dict) -> LyricResult:
    return LyricResult(
        track_name=item.get("songTitle") or "",
        artist_name=item.get("artistName") or "",
        album_name=item.get("albumName") or "",
        duration=num(item.get("durationSeconds") or item.get("duration")),
        plain=item.get("plainLyric") or "",
        synced=item.get("syncedLyrics") or "",
        source="SimpMusic",
    )


def _items(data) -> list[dict]:
    if not isinstance(data, dict) or data.get("success") is not True:
        return []
    items = data.get("data")
    items = items if isinstance(items, list) else [items] if isinstance(items, dict) else []
    return [i for i in items if isinstance(i, dict)]


async def search(session: aiohttp.ClientSession, query: str) -> list[LyricResult]:
    if not query.strip():
        return []
    data = await get_json(session, f"{API}/search",
                          {"q": query.strip(), "limit": SEARCH_LIMIT, "offset": 0}, allow_404=True)
    results = [_normalize(i) for i in _items(data)]
    return [r for r in results if r.track_name or r.plain or r.synced]


async def by_video(session: aiohttp.ClientSession, video_id: str) -> list[LyricResult]:
    """All community lyrics for a YouTube video, sorted by votes on the server."""
    data = await get_json(session, f"{API}/{video_id}", {"limit": 10, "offset": 0}, allow_404=True)
    return [_normalize(i) for i in _items(data)]


async def first_by_video(session: aiohttp.ClientSession, video_id: str) -> Optional[LyricResult]:
    items = await by_video(session, video_id)
    return items[0] if items else None
