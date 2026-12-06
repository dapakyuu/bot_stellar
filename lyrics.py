"""Lyric search ported from the Stellar extension.

Sources: LRCLIB, SimpMusic (by query and by YouTube video ID) and MusicBrainz
metadata for Smart Search. No AI is involved, same as the extension.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Optional

import aiohttp
from pykakasi import kakasi

log = logging.getLogger("stellar.lyrics")

USER_AGENT = "StellarDiscordBot/2.0 (+https://github.com/dapakyuu/bot_stellar)"
LRCLIB_SEARCH = "https://lrclib.net/api/search"
SIMPMUSIC_API = "https://api-lyrics.simpmusic.org/v1"
MUSICBRAINZ_API = "https://musicbrainz.org/ws/2/recording/"
SIMPMUSIC_SEARCH_LIMIT = 10
SMART_MAX_CANDIDATES = 5
MUSICBRAINZ_DELAY = 1.1


class LyricsError(Exception):
    pass


@dataclass
class LyricResult:
    track_name: str
    artist_name: str = ""
    album_name: str = ""
    duration: float = 0
    instrumental: bool = False
    plain: str = ""
    synced: str = ""
    source: str = "LRCLIB"

    @property
    def has_synced(self) -> bool:
        return bool(self.synced.strip())

    def key(self) -> str:
        return "|".join((self.track_name, self.artist_name, self.album_name)).lower().strip()


@dataclass
class LyricLine:
    time: float
    text: str
    romaji: str = ""


# ---------------------------------------------------------------- romaji

_kakasi = kakasi()
_JAPANESE = re.compile(r"[぀-ヿ㐀-鿿ｦ-ﾟ]")


def romanize(text: str) -> str:
    """Hepburn romaji (spaced, like kuroshiro's spaced mode) for Japanese lines only."""
    if not text or not _JAPANESE.search(text):
        return ""
    parts = [item["hepburn"].strip() for item in _kakasi.convert(text)]
    return re.sub(r"\s+", " ", " ".join(p for p in parts if p)).strip()


# ---------------------------------------------------------------- parsing

def clean_search_title(title: str) -> str:
    if not title:
        return ""
    patterns = [
        r"\s*[\|\-–—]\s*official\s*(music\s*)?(video|mv|audio).*$",
        r"\s*[\|\-–—]\s*official.*$",
        r"\s*[\|\-–—]\s*lyrics?.*$",
        r"\s*\(official.*?\)",
        r"\s*\[official.*?\]",
        r"\s*\(lyrics?.*?\)",
        r"\s*\[lyrics?.*?\]",
    ]
    for pattern in patterns:
        title = re.sub(pattern, "", title, flags=re.I)
    return title.strip()


_LRC_TAG = re.compile(r"\[(\d{1,2}):(\d{2})(?::(\d{2}))?(?:[.:](\d{1,3}))?\]")


def parse_lrc(lrc: str) -> list[LyricLine]:
    result: list[LyricLine] = []
    for line in (lrc or "").splitlines():
        if not line.strip():
            continue
        matches = list(_LRC_TAG.finditer(line))
        if not matches:
            continue
        text = re.sub(r"\[[^\]]+\]", "", line).strip()
        for m in matches:
            if m.group(3) is not None:
                hours, minutes, seconds = int(m.group(1)), int(m.group(2)), int(m.group(3))
            else:
                hours, minutes, seconds = 0, int(m.group(1)), int(m.group(2))
            fraction = 0.0
            if m.group(4) is not None:
                frac = m.group(4)
                fraction = int(frac) / (10 ** len(frac))
            result.append(LyricLine(hours * 3600 + minutes * 60 + seconds + fraction, text))
    result.sort(key=lambda item: item.time)
    return result


def _num(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _normalize_lrclib(data) -> list[LyricResult]:
    if not isinstance(data, list):
        return []
    results = [
        LyricResult(
            track_name=item.get("trackName") or "",
            artist_name=item.get("artistName") or "",
            album_name=item.get("albumName") or "",
            duration=_num(item.get("duration")),
            instrumental=bool(item.get("instrumental")),
            plain=item.get("plainLyrics") or "",
            synced=item.get("syncedLyrics") or "",
            source="LRCLIB",
        )
        for item in data if isinstance(item, dict)
    ]
    return [r for r in results if r.track_name or r.plain or r.synced]


def _normalize_simpmusic(item: dict) -> LyricResult:
    return LyricResult(
        track_name=item.get("songTitle") or item.get("trackName") or item.get("title") or "",
        artist_name=item.get("artistName") or item.get("artist") or "",
        album_name=item.get("albumName") or item.get("album") or "",
        duration=_num(item.get("duration")),
        instrumental=bool(item.get("instrumental")),
        plain=item.get("plainLyric") or item.get("plainLyrics") or "",
        synced=item.get("syncedLyrics") or item.get("syncedLyric") or "",
        source="SimpMusic",
    )


def merge_unique(target: list[LyricResult], results: list[LyricResult]) -> None:
    keys = {item.key() for item in target}
    for item in results:
        if item.key() not in keys:
            target.append(item)
            keys.add(item.key())


# ---------------------------------------------------------------- client

class LyricsClient:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self._mb_lock = asyncio.Lock()
        self._mb_last = 0.0

    async def _get(self, url: str, params: Optional[dict] = None):
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        try:
            async with self.session.get(url, params=params, headers=headers,
                                        timeout=aiohttp.ClientTimeout(total=15)) as response:
                if not 200 <= response.status < 300:
                    raise LyricsError(f"HTTP {response.status} dari {url.split('/')[2]}")
                return await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            raise LyricsError(f"Gagal menghubungi {url.split('/')[2]}") from exc

    async def lrclib(self, track: str, artist: str = "") -> list[LyricResult]:
        query = f"{track} {artist}".strip()
        if not query:
            return []
        return _normalize_lrclib(await self._get(LRCLIB_SEARCH, {"q": query}))

    async def simpmusic_search(self, query: str) -> list[LyricResult]:
        if not query.strip():
            return []
        data = await self._get(f"{SIMPMUSIC_API}/search",
                               {"q": query.strip(), "limit": SIMPMUSIC_SEARCH_LIMIT, "offset": 0})
        if not isinstance(data, dict) or data.get("success") is False:
            return []
        items = [_normalize_simpmusic(i) for i in data.get("data") or [] if isinstance(i, dict)]
        return [r for r in items if r.track_name or r.plain or r.synced]

    async def simpmusic_video(self, video_id: str) -> Optional[LyricResult]:
        data = await self._get(f"{SIMPMUSIC_API}/{video_id}")
        if not isinstance(data, dict) or data.get("success") is False:
            return None
        items = data.get("data") or []
        return _normalize_simpmusic(items[0]) if items and isinstance(items[0], dict) else None

    async def musicbrainz(self, query: str) -> list[tuple[str, str]]:
        async with self._mb_lock:
            wait = MUSICBRAINZ_DELAY - (time.monotonic() - self._mb_last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._mb_last = time.monotonic()
            data = await self._get(MUSICBRAINZ_API, {"query": query, "limit": 5, "fmt": "json"})
        recordings = data.get("recordings") if isinstance(data, dict) else None
        candidates = []
        for rec in recordings or []:
            title = (rec.get("title") or "").strip()
            artist = ", ".join(c["artist"].get("name", "") for c in rec.get("artist-credit") or []
                               if isinstance(c, dict) and isinstance(c.get("artist"), dict)).strip()
            if title:
                candidates.append((int(rec.get("score") or 0), title, artist))
        candidates.sort(key=lambda c: c[0], reverse=True)
        return [(title, artist) for _, title, artist in candidates]

    async def _add_simpmusic(self, target: list[LyricResult], query: str) -> None:
        try:
            merge_unique(target, await self.simpmusic_search(query))
        except LyricsError as exc:
            log.info("SimpMusic search skipped: %s", exc)

    async def smart_search(self, video_title: str) -> list[LyricResult]:
        """Same steps as the extension's Smart Search."""
        title = clean_search_title(video_title) or video_title
        try:
            # 1. LRCLIB directly.
            results = await self.lrclib(title)
            if results:
                has_synced = any(r.has_synced for r in results)
                if len(results) <= 5 or not has_synced:
                    await self._add_simpmusic(results, title)
                return results
            # 2-3. MusicBrainz metadata, then LRCLIB per candidate.
            candidates = (await self.musicbrainz(title))[:SMART_MAX_CANDIDATES]
            if not candidates:
                raise LyricsError("MusicBrainz tidak menemukan kandidat lagu.")
            smart: list[LyricResult] = []
            for cand_title, cand_artist in candidates:
                try:
                    merge_unique(smart, await self.lrclib(cand_title, cand_artist))
                except LyricsError as exc:
                    log.info("Smart candidate failed %s: %s", cand_title, exc)
            # 4. SimpMusic when LRCLIB is thin or unsynced.
            if len(smart) <= 5 or not any(r.has_synced for r in smart):
                await self._add_simpmusic(smart, title)
            if not smart:
                raise LyricsError("Smart Search tidak menemukan lirik.")
            return smart
        except LyricsError as exc:
            log.info("Smart Search failed, falling back to LRCLIB: %s", exc)
            return await self.lrclib(title)


def best_index(results: list[LyricResult], duration: Optional[int]) -> int:
    """Prefer a synced result whose length matches the playing track."""
    if duration:
        for i, r in enumerate(results):
            if r.has_synced and r.duration and abs(r.duration - duration) <= 4:
                return i
    return 0
