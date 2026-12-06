"""Genius through LyricsGenius (https://github.com/johnwmillr/LyricsGenius).

Plain lyrics only (Genius has no timestamps). Needs GENIUS_ACCESS_TOKEN in
.env; without it this source is skipped. Lyrics pages are scraped, which
takes a few seconds each, so only the top hits are fetched.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import threading

from ..models import LyricResult, LyricsError

log = logging.getLogger("stellar.lyrics.genius")

_client = None
_lock = threading.Lock()


def enabled() -> bool:
    return bool(os.getenv("GENIUS_ACCESS_TOKEN", "").strip())


def _genius():
    global _client
    with _lock:
        if _client is None:
            import lyricsgenius
            _client = lyricsgenius.Genius(os.getenv("GENIUS_ACCESS_TOKEN", "").strip(), timeout=15,
                                          retries=1, remove_section_headers=True)
    return _client


def _clean(text: str) -> str:
    # Older pages start with "123 Contributors ... Lyrics" and may end with "Embed".
    text = re.sub(r"^\d+\s+Contributors?.*?Lyrics", "", text, count=1, flags=re.S)
    text = re.sub(r"\d*\s*Embed\s*$", "", text)
    return text.strip()


def _search(query: str, limit: int) -> list[LyricResult]:
    genius = _genius()
    hits = (genius.search_songs(query, per_page=limit) or {}).get("hits") or []
    found = []
    for hit in hits[:limit]:
        song = hit.get("result") or {}
        if not song.get("id"):
            continue
        lyrics = genius.lyrics(song_id=song["id"], remove_section_headers=True)
        if not lyrics:
            continue
        found.append(LyricResult(track_name=song.get("title") or "",
                                 artist_name=(song.get("primary_artist") or {}).get("name", ""),
                                 plain=_clean(lyrics), source="Genius"))
    return found


async def search(query: str, limit: int = 2) -> list[LyricResult]:
    if not enabled() or not query.strip():
        return []
    try:
        return await asyncio.wait_for(asyncio.to_thread(_search, query.strip(), limit), 30)
    except asyncio.TimeoutError as exc:
        raise LyricsError("Genius terlalu lama merespons") from exc
    except Exception as exc:  # requests/HTTP errors from lyricsgenius
        raise LyricsError(f"Genius gagal: {exc}") from exc
