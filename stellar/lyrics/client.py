"""Lyric search across every source.

Smart Search queries all sources at once and returns one list, most similar
to the playing song first. Manual search can be limited to one source with
the source picker in the lyrics panel (see SOURCES).
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Awaitable, Optional

import aiohttp

from .matching import Query, clean_search_title, guess_queries, rank
from .models import LyricResult, LyricsError, merge_unique
from .sources import betterlyrics, captions, genius, lrclib, megalobiz, synced, ytmusic
from .sources.musicbrainz import MusicBrainz

log = logging.getLogger("stellar.lyrics")

MAX_RESULTS = 25          # Discord select menu limit
CONFIDENT = 70            # an LRCLIB match this good makes MusicBrainz unnecessary
MB_CANDIDATES = 3
SMART_TIMEOUT = 15        # slow sources that miss this are left out of Smart Search

# Source picker for manual search: key -> label. "all" combines everything.
SOURCES = {
    "all": "Semua sumber",
    "lrclib": "LRCLIB",
    "synced": "Musixmatch, NetEase, Megalobiz",
    "betterlyrics": "Better Lyrics (+ Kugou)",
    "ytmusic": "YouTube Music",
    "genius": "Genius",
    "captions": "YouTube CC (subtitle video)",
    "musicbrainz": "MusicBrainz + LRCLIB",
}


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


def _diverse(results: list[LyricResult], limit: int = MAX_RESULTS) -> list[LyricResult]:
    """Top results by score, but every source keeps its best entry in the dropdown."""
    picked: list[LyricResult] = []
    seen: set[str] = set()
    for item in results:  # already ranked
        if item.source not in seen:
            seen.add(item.source)
            picked.append(item)
    for item in results:
        if len(picked) >= limit:
            break
        if item not in picked:
            picked.append(item)
    order = {id(item): i for i, item in enumerate(results)}
    return sorted(picked[:limit], key=lambda item: order[id(item)])


async def _gather(jobs: list[Awaitable], timeout: Optional[float] = None) -> list[LyricResult]:
    """Run sources in parallel; with a timeout, keep what finished and drop the rest."""
    tasks = [asyncio.ensure_future(job) for job in jobs]
    if not tasks:
        return []
    done, pending = await asyncio.wait(tasks, timeout=timeout)
    for task in pending:
        task.cancel()
    if pending:
        log.info("%d lyric source(s) too slow, skipped", len(pending))
    results: list[LyricResult] = []
    for task in tasks:
        if task in done and not task.cancelled() and task.exception() is None:
            merge_unique(results, task.result())
    return results


class LyricsClient:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self.musicbrainz = MusicBrainz(session)

    # ------------------------------------------------------------ per source
    def _jobs(self, source: str, queries: list[Query], duration: Optional[float],
              video_id: Optional[str] = None, track_captions: Optional[dict] = None,
              quick: bool = False) -> list[Awaitable]:
        best = queries[0]
        s = self.session
        if source == "lrclib":
            jobs = []
            for q in queries[:3]:
                jobs.append(_safe("LRCLIB exact", lrclib.get_exact(s, q.title, q.artist, duration)))
                jobs.append(_safe("LRCLIB fields", lrclib.search_fields(s, q.title, q.artist)))
                jobs.append(_safe("LRCLIB search", lrclib.search(s, q.text)))
            return jobs
        if source == "synced":
            jobs = [_safe("syncedlyrics", synced.search(best.title, best.artist, duration)),
                    _safe("Megalobiz", megalobiz.search(s, best.title, best.artist, duration))]
            if best.artist:
                # The artist is often guessed from the channel name; providers then miss
                # a song they find by title alone.
                jobs.append(_safe("syncedlyrics title", synced.search(best.title, "", duration)))
                jobs.append(_safe("Megalobiz title", megalobiz.search(s, best.title, "", duration)))
            return jobs
        if source == "betterlyrics":
            return [_safe("Better Lyrics", betterlyrics.ttml(s, best.title, best.artist, "", duration)),
                    _safe("Kugou", betterlyrics.kugou(s, best.title, best.artist, "", duration))]
        if source == "ytmusic":
            jobs = [_safe("YouTube Music search", ytmusic.search(best.text))]
            if video_id:
                jobs.append(_safe("YouTube Music video", ytmusic.by_video(video_id)))
            return jobs
        if source == "genius":
            return [_safe("Genius", genius.search(best.text, limit=1 if quick else 2))]
        if source == "captions":
            return [_safe("YouTube CC", captions.from_track(s, best.title, best.artist, duration,
                                                            track_captions))]
        if source == "musicbrainz":
            return [self._musicbrainz(queries, duration)]
        raise ValueError(f"unknown lyric source {source!r}")

    async def _musicbrainz(self, queries: list[Query], duration: Optional[float]) -> list[LyricResult]:
        try:
            best = queries[0]
            if best.artist:
                esc = lambda t: t.replace('"', " ")  # noqa: E731
                mb_query = f'recording:"{esc(best.title)}" AND artist:"{esc(best.artist)}"'
            else:
                mb_query = best.text
            candidates = [c for c in await self.musicbrainz.recordings(mb_query, limit=10)
                          if not re.search(r"cover|karaoke|instrumental|remix", c[0], re.I)]
        except LyricsError as exc:
            log.info("MusicBrainz skipped: %s", exc)
            return []
        if duration:  # prefer recordings with the same length
            candidates.sort(key=lambda c: abs(c[2] - duration) if c[2] else 999)
        jobs = []
        for title, artist, length in candidates[:MB_CANDIDATES]:
            jobs.append(_safe("LRCLIB exact", lrclib.get_exact(self.session, title, artist,
                                                                duration or length or None)))
            jobs.append(_safe("LRCLIB fields", lrclib.search_fields(self.session, title, artist)))
        return await _gather(jobs)

    # ------------------------------------------------------------ public
    async def smart_search(self, video_title: str, uploader: str = "", duration: Optional[float] = None,
                           video_id: Optional[str] = None, track: str = "", artist: str = "",
                           track_captions: Optional[dict] = None) -> list[LyricResult]:
        """Every source at once, merged into one list ordered by similarity."""
        queries = guess_queries(video_title, uploader, track, artist)
        if not queries:
            return []
        fast = [k for k in SOURCES if k not in ("all", "musicbrainz")]
        jobs = [j for key in fast
                for j in self._jobs(key, queries, duration, video_id, track_captions, quick=True)]
        results = rank(await _gather(jobs, SMART_TIMEOUT), queries, duration)
        if not any(r.source == "LRCLIB" and r.has_synced and r.score >= CONFIDENT for r in results):
            merge_unique(results, await self._musicbrainz(queries, duration))
        return _diverse(rank(results, queries, duration))

    async def search(self, query: str, duration: Optional[float] = None, source: str = "all",
                     video_id: Optional[str] = None, track_captions: Optional[dict] = None
                     ) -> list[LyricResult]:
        """Manual search: the text is treated as "title artist"."""
        query = clean_search_title(query) or query
        queries = guess_queries(query) or [Query(query)]  # splits "Artist - Title"
        if Query(query) not in queries:
            queries.append(Query(query))
        keys = [k for k in SOURCES if k != "all"] if source == "all" else [source]
        jobs = [j for key in keys for j in self._jobs(key, queries, duration, video_id, track_captions)]
        return _diverse(rank(await _gather(jobs), queries, duration))
