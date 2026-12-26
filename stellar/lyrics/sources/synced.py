"""syncedlyrics (https://github.com/moehmeni/syncedlyrics) providers.

Each provider is queried separately so every one becomes its own entry in
the result dropdown. The library is blocking, so calls run in threads. Its
own LRCLIB provider is skipped because LRCLIB is queried directly, and Megalobiz
because its scraper no longer works (see sources/megalobiz.py).
Providers return lyrics without song metadata, so the entry carries the
search title and artist.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from ..models import LyricResult, lrc_length

log = logging.getLogger("stellar.lyrics.synced")

TIMEOUT = 12


_cache: list = []


def _providers():
    """Created once: each instance adds a log handler and Musixmatch caches its token."""
    if not _cache:
        # Genius is left out: it is queried through LyricsGenius (sources/genius.py).
        from syncedlyrics.providers import Musixmatch, NetEase
        _cache.extend([Musixmatch(), NetEase()])
    return _cache


def _fetch(provider, term: str):
    try:
        return provider.get_lrc(term)
    except Exception as exc:  # providers raise anything: HTTP errors, parse errors, KeyError
        log.info("syncedlyrics %s failed: %s", provider, exc)
        return None


async def search(title: str, artist: str = "", duration: Optional[float] = None) -> list[LyricResult]:
    term = f"{title} {artist}".strip()
    if not term:
        return []
    try:
        providers = _providers()
    except ImportError:
        log.warning("syncedlyrics is not installed")
        return []

    async def run(provider) -> Optional[LyricResult]:
        try:
            lyrics = await asyncio.wait_for(asyncio.to_thread(_fetch, provider, term), TIMEOUT)
        except asyncio.TimeoutError:
            return None
        if not lyrics or not (lyrics.synced or lyrics.unsynced):
            return None
        synced = lyrics.synced or ""
        length = lrc_length(synced)
        if duration and length > duration + 10:
            return None  # lyrics run past the end of the song: a different track
        return LyricResult(track_name=title, artist_name=artist, duration=0,
                           plain=lyrics.unsynced or "", synced=synced, source=str(provider))

    found = await asyncio.gather(*(run(p) for p in providers))
    return [r for r in found if r]
