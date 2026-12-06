"""Better Lyrics API (https://docs.betterlyrics.org/).

/getLyrics returns Apple-style TTML (word synced); /kugou/getLyrics returns
LRC. No key is needed for cached songs; an uncached song without a key gets
401, which is treated as "not found". Limits are per IP (about 15 requests
per window), so only the best guess is queried.
"""
from __future__ import annotations

import logging
import os
import re
import xml.etree.ElementTree as ET
from typing import Optional

import aiohttp

from ..models import LyricResult, LyricsError
from .http import USER_AGENT

log = logging.getLogger("stellar.lyrics.betterlyrics")

API = "https://api.betterlyrics.org"
_TT = "{http://www.w3.org/ns/ttml}"
_ROLE = "{http://www.w3.org/ns/ttml#metadata}role"


def _seconds(value: str) -> Optional[float]:
    """TTML clock: HH:MM:SS.mmm, M:SS.mmm or SS.mmm."""
    if not value:
        return None
    try:
        total = 0.0
        for part in value.strip().rstrip("s").split(":"):
            total = total * 60 + float(part)
        return total
    except ValueError:
        return None


def _stamp(seconds: float) -> str:
    minutes, sec = divmod(max(0.0, seconds), 60)
    return f"[{int(minutes):02d}:{sec:05.2f}]"


def _line_text(p: ET.Element) -> str:
    parts: list[str] = []

    def walk(node: ET.Element) -> None:
        if node.get(_ROLE) == "x-bg":  # background vocals
            return
        if node.text:
            parts.append(node.text)
        for child in node:
            walk(child)
            if child.tail:
                parts.append(child.tail)

    walk(p)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def ttml_to_lrc(ttml: str) -> tuple[str, str]:
    """(synced LRC, plain text)."""
    root = ET.fromstring(ttml)
    synced, plain = [], []
    for p in root.iter(f"{_TT}p"):
        text = _line_text(p)
        if not text:
            continue
        plain.append(text)
        start = _seconds(p.get("begin", ""))
        if start is not None:
            synced.append(f"{_stamp(start)}{text}")
    return "\n".join(synced), "\n".join(plain)


async def _get(session: aiohttp.ClientSession, path: str, params: dict):
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    key = os.getenv("BETTERLYRICS_API_KEY", "")
    if key:
        headers["X-API-Key"] = key
    try:
        async with session.get(f"{API}{path}", params=params, headers=headers,
                               timeout=aiohttp.ClientTimeout(total=15)) as response:
            if response.status in (401, 404):
                return None  # not cached and no key, or unknown song
            if response.status == 429:
                raise LyricsError("Batas permintaan Better Lyrics tercapai, coba lagi sebentar lagi")
            if not 200 <= response.status < 300:
                raise LyricsError(f"HTTP {response.status} dari Better Lyrics")
            return await response.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        raise LyricsError("Gagal menghubungi Better Lyrics") from exc


def _params(title: str, artist: str, album: str, duration: Optional[float]) -> dict:
    return {"s": title, "a": artist, "al": album or "", "d": int(duration or 0)}


async def ttml(session: aiohttp.ClientSession, title: str, artist: str = "", album: str = "",
               duration: Optional[float] = None) -> list[LyricResult]:
    if not title:
        return []
    data = await _get(session, "/getLyrics", _params(title, artist, album, duration))
    raw = data.get("ttml") if isinstance(data, dict) else None
    if not raw:
        return []
    try:
        synced, plain = ttml_to_lrc(raw)
    except ET.ParseError as exc:
        log.info("Better Lyrics TTML parse failed: %s", exc)
        return []
    return [LyricResult(track_name=title, artist_name=artist, album_name=album,
                        duration=duration or 0, synced=synced, plain=plain, source="Better Lyrics")]


async def kugou(session: aiohttp.ClientSession, title: str, artist: str = "", album: str = "",
                duration: Optional[float] = None) -> list[LyricResult]:
    if not title:
        return []
    data = await _get(session, "/kugou/getLyrics", _params(title, artist, album, duration))
    lrc = data.get("lyrics") if isinstance(data, dict) else None
    if not lrc or "[" not in lrc:
        return []
    return [LyricResult(track_name=title, artist_name=artist, album_name=album,
                        duration=duration or 0, synced=lrc, source="Kugou")]
