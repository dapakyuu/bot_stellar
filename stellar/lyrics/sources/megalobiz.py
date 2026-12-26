"""Megalobiz public API (https://megalobiz.com/developers).

No key is needed (30 requests per minute, 1,000 per day per IP). syncedlyrics
still scrapes the old search page, which now answers 410 Gone. Fair use asks for
a link back to the lyric's page, kept in LyricResult.url.
"""
from __future__ import annotations

from typing import Optional

import aiohttp

from ..models import LyricResult, lrc_length, num
from .http import get_json

API = "https://api.megalobiz.com/api/public/v1"
PAGES = ("https://megalobiz.com/", "https://www.megalobiz.com/")


async def search(session: aiohttp.ClientSession, title: str, artist: str = "",
                 duration: Optional[float] = None) -> list[LyricResult]:
    from syncedlyrics.utils import get_best_match  # same matching as the other providers

    if not title.strip():
        return []
    params = {"title": title, "limit": 5}
    if artist:
        params["artist"] = artist
    if duration:
        params["duration"] = round(duration)
    data = await get_json(session, f"{API}/search", params)
    songs = [s for s in (data.get("results") if isinstance(data, dict) else None) or []
             if isinstance(s, dict) and s.get("id")]
    song = get_best_match(songs, f"{title} {artist}".strip(),
                          lambda s: f"{s.get('title') or ''} {s.get('artist') or ''}")
    if not song:
        return []
    sheet = await get_json(session, f"{API}/lrc/{song['id']}", allow_404=True)
    synced = (sheet.get("lrc") if isinstance(sheet, dict) else None) or ""
    length = lrc_length(synced)
    if not length or (duration and length > duration + 10):
        return []  # no timestamps, or lyrics run past the end of the song: a different track
    url = song.get("url") or ""
    return [LyricResult(track_name=song.get("title") or title, artist_name=song.get("artist") or "",
                        duration=num(song.get("duration")), synced=synced, source="Megalobiz",
                        url=url if url.startswith(PAGES) else "")]
