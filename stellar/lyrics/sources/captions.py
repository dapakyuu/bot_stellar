"""Synced lyrics from a YouTube video's uploader subtitles.

Same idea as YouTube-to-Synced-Lyrics (https://github.com/SharnavM/YouTube-to-Synced-Lyrics):
each caption cue becomes one LRC line. Only subtitles uploaded by the
channel are used, never auto-generated ones. The caption URLs are collected
by yt-dlp when the song starts (Track.captions), so no extra YouTube call is
needed for the playing song.
"""
from __future__ import annotations

import asyncio
import re
from typing import Optional

import aiohttp

from ..models import LyricResult, LyricsError
from .http import get_json

# Languages tried first; the rest follow in YouTube's order.
PREFERRED = ("ja", "en", "id", "ko", "zh-Hans", "zh-Hant")


def _stamp(ms: float) -> str:
    minutes, sec = divmod(max(0.0, ms) / 1000, 60)
    return f"[{int(minutes):02d}:{sec:05.2f}]"


def json3_to_lrc(data: dict) -> str:
    lines = []
    for event in data.get("events") or []:
        if "segs" not in event or "tStartMs" not in event:
            continue
        text = "".join(seg.get("utf8", "") for seg in event["segs"])
        text = re.sub(r"\s+", " ", text.replace("\n", " ").replace("♪", " ")).strip()
        if re.search(r"\w", text) and not re.fullmatch(r"[\[(（【]?(music|音楽|♪+)[\])）】]?", text, re.I):
            lines.append(f"{_stamp(event['tStartMs'])}{text}")
    return "\n".join(lines)


def _ordered(captions: dict) -> list[tuple[str, str]]:
    """The first track is the video's own language (see resolve_stream), then PREFERRED."""
    items = list(captions.items())
    if not items:
        return []
    first, rest = items[0], dict(items[1:])

    def rank(lang: str) -> int:
        base = lang.split("-")[0]
        for i, pref in enumerate(PREFERRED):
            if lang == pref or base == pref:
                return i
        return len(PREFERRED)
    return [first] + sorted(rest.items(), key=lambda kv: rank(kv[0]))


async def from_track(session: aiohttp.ClientSession, title: str, artist: str,
                     duration: Optional[float], captions: Optional[dict], limit: int = 3
                     ) -> list[LyricResult]:
    if not captions:
        return []

    async def one(lang: str, url: str) -> Optional[LyricResult]:
        try:
            data = await get_json(session, url)
        except LyricsError:
            return None
        lrc = json3_to_lrc(data) if isinstance(data, dict) else ""
        if not lrc:
            return None
        return LyricResult(track_name=title, artist_name=artist, album_name=f"CC {lang}",
                           duration=duration or 0, synced=lrc, source="YouTube CC")

    found = await asyncio.gather(*(one(lang, url) for lang, url in _ordered(captions)[:limit]))
    return [r for r in found if r]
