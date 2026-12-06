"""YouTube Music lyrics through ytmusicapi (https://ytmusicapi.readthedocs.io/).

Lyrics come from the song's "Lyrics" tab (usually provided by Musixmatch),
with line timestamps when YouTube Music has them. No login is needed. The
library is blocking, so calls run in a thread.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from typing import Optional

from ..models import LyricResult, LyricsError

log = logging.getLogger("stellar.lyrics.ytmusic")

_client = None
_lock = threading.Lock()


def _yt():
    global _client
    with _lock:
        if _client is None:
            from ytmusicapi import YTMusic
            _client = YTMusic()
    return _client


def _stamp(ms: int) -> str:
    minutes, sec = divmod(max(0, ms) / 1000, 60)
    return f"[{int(minutes):02d}:{sec:05.2f}]"


def _lyrics_for(video_id: str) -> Optional[LyricResult]:
    yt = _yt()
    watch = yt.get_watch_playlist(videoId=video_id, limit=1)
    browse_id = watch.get("lyrics")
    if not browse_id:
        return None
    data = yt.get_lyrics(browse_id, timestamps=True) or {}
    tracks = watch.get("tracks") or [{}]
    meta = tracks[0] if tracks else {}
    title = meta.get("title") or ""
    artist = ", ".join(a.get("name", "") for a in meta.get("artists") or [] if isinstance(a, dict))
    album = (meta.get("album") or {}).get("name", "") if isinstance(meta.get("album"), dict) else ""
    length = meta.get("length") or ""
    duration = 0.0
    try:
        for part in str(length).split(":") if length else []:
            duration = duration * 60 + float(part or 0)
    except ValueError:
        duration = 0.0
    lines = data.get("lyrics")
    source_note = (data.get("source") or "").replace("Source: ", "")
    result = LyricResult(track_name=title, artist_name=artist, album_name=album, duration=duration,
                         source="YouTube Music" + (f" ({source_note})" if source_note else ""))
    if data.get("hasTimestamps") and isinstance(lines, list):
        result.synced = "\n".join(f"{_stamp(line.start_time)}{line.text}" for line in lines)
        result.plain = "\n".join(line.text for line in lines)
    elif isinstance(lines, str):
        result.plain = lines
    return result if (result.synced or result.plain) else None


def _search(query: str, limit: int) -> list[LyricResult]:
    found = []
    for song in _yt().search(query, filter="songs", limit=limit)[:limit]:
        video_id = song.get("videoId")
        if not video_id:
            continue
        item = _lyrics_for(video_id)
        if item:
            found.append(item)
    return found


async def _run(func, *args):
    try:
        return await asyncio.wait_for(asyncio.to_thread(func, *args), 20)
    except asyncio.TimeoutError as exc:
        raise LyricsError("YouTube Music terlalu lama merespons") from exc
    except LyricsError:
        raise
    except Exception as exc:  # ytmusicapi raises plain Exceptions for HTTP and parsing
        raise LyricsError(f"YouTube Music gagal: {exc}") from exc


async def by_video(video_id: str) -> list[LyricResult]:
    if not video_id:
        return []
    item = await _run(_lyrics_for, video_id)
    return [item] if item else []


async def search(query: str, limit: int = 2) -> list[LyricResult]:
    if not query.strip():
        return []
    return await _run(_search, query.strip(), limit)
