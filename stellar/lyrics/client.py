"""Lyric search across every source.

Priority in the result dropdown: syncedlyrics providers and LRCLIB first,
then MusicBrainz-assisted LRCLIB matches, then SimpMusic. Within a group,
results are ordered by how well they match the playing song.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Optional

import aiohttp

from .matching import Query, clean_search_title, guess_queries, rank
from .models import LyricResult, LyricsError, merge_unique
from .sources import lrclib, simpmusic, synced
from .sources.musicbrainz import MusicBrainz

log = logging.getLogger("stellar.lyrics")

MAX_RESULTS = 25          # Discord select menu limit
CONFIDENT = 70            # score that ends Smart Search early
MB_CANDIDATES = 3


async def _safe(label: str, job: Awaitable) -> list[LyricResult]:
    try:
        result = await job
    except LyricsError as exc:
        log.info("%s skipped: %s", label, exc)
        return []
    except Exception:
        log.exception("%s crashed", label)
        return []
    if result is None:
        return []
    return result if isinstance(result, list) else [result]


class LyricsClient:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self.musicbrainz = MusicBrainz(session)

    # ------------------------------------------------------------ single sources
    async def lrclib(self, query: str) -> list[LyricResult]:
        return await lrclib.search(self.session, query)

    async def simpmusic_video(self, video_id: str) -> Optional[LyricResult]:
        return await simpmusic.first_by_video(self.session, video_id)

    # ------------------------------------------------------------ combined
    async def _primary(self, queries: list[Query], duration: Optional[float]) -> list[LyricResult]:
        """syncedlyrics + LRCLIB for the best guesses, all in parallel."""
        best = queries[0]
        jobs = [_safe("syncedlyrics", synced.search(best.title, best.artist, duration))]
        for q in queries[:3]:
            jobs.append(_safe("LRCLIB exact", lrclib.get_exact(self.session, q.title, q.artist, duration)))
            jobs.append(_safe("LRCLIB fields", lrclib.search_fields(self.session, q.title, q.artist)))
            jobs.append(_safe("LRCLIB search", lrclib.search(self.session, q.text)))
        results: list[LyricResult] = []
        for batch in await asyncio.gather(*jobs):
            merge_unique(results, batch)
        return results

    async def _musicbrainz(self, queries: list[Query], duration: Optional[float]) -> list[LyricResult]:
        found: list[LyricResult] = []
        try:
            candidates = await self.musicbrainz.recordings(queries[0].text)
        except LyricsError as exc:
            log.info("MusicBrainz skipped: %s", exc)
            return found
        if duration:  # prefer recordings with the same length
            candidates.sort(key=lambda c: abs(c[2] - duration) if c[2] else 999)
        jobs = []
        for title, artist, length in candidates[:MB_CANDIDATES]:
            jobs.append(_safe("LRCLIB exact", lrclib.get_exact(self.session, title, artist,
                                                                duration or length or None)))
            jobs.append(_safe("LRCLIB fields", lrclib.search_fields(self.session, title, artist)))
        for batch in await asyncio.gather(*jobs):
            merge_unique(found, batch)
        return found

    async def _simpmusic(self, query: str, video_id: Optional[str]) -> list[LyricResult]:
        jobs = [_safe("SimpMusic search", simpmusic.search(self.session, query))]
        if video_id:
            jobs.append(_safe("SimpMusic video", simpmusic.by_video(self.session, video_id)))
        results: list[LyricResult] = []
        for batch in await asyncio.gather(*jobs):
            merge_unique(results, batch)
        return results

    async def smart_search(self, video_title: str, uploader: str = "", duration: Optional[float] = None,
                           video_id: Optional[str] = None, track: str = "", artist: str = ""
                           ) -> list[LyricResult]:
        queries = guess_queries(video_title, uploader, track, artist)
        if not queries:
            return []
        results = rank(await self._primary(queries, duration), queries, duration)
        confident = any(r.has_synced and r.score >= CONFIDENT and r.source == "LRCLIB" for r in results)
        if not confident:
            merge_unique(results, await self._musicbrainz(queries, duration))
        merge_unique(results, await self._simpmusic(queries[0].text, video_id))
        return rank(results, queries, duration)[:MAX_RESULTS]

    async def search(self, query: str, duration: Optional[float] = None) -> list[LyricResult]:
        """Manual search: the text is treated as "title artist"."""
        query = clean_search_title(query) or query
        queries = [Query(query)]
        results = await self._primary(queries, duration)
        if not results:
            results = await self._musicbrainz(queries, duration)
        merge_unique(results, await self._simpmusic(query, None))
        return rank(results, queries, duration)[:MAX_RESULTS]
