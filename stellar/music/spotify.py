"""Spotify links: track lists come from Spotify's public embed page (no API key).

Spotify audio is DRM-protected, so every track is played from its YouTube
match, found right before it plays (see player.match_pending).
"""
from __future__ import annotations

import json
import re
from typing import Optional

import aiohttp

from .player import PENDING, Track

SPOTIFY_URL = re.compile(
    r"^https?://open\.spotify\.com/(?:intl-[\w-]+/)?(?:embed/)?(track|album|playlist)/([A-Za-z0-9]{10,})", re.I)
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S)
EMBED_LIMIT = 100  # the embed page lists at most 100 tracks


class SpotifyError(Exception):
    pass


def is_spotify(url: str) -> bool:
    return bool(SPOTIFY_URL.match(url.strip()))


def _track(title: str, artists: str, duration_ms: Optional[int], requester: str, requester_id: int) -> Track:
    artists = artists.replace("\u00a0", " ").strip()
    first = artists.split(",")[0].strip()
    return Track(url=f"{PENDING}{first} - {title}", title=title, uploader=artists or "Unknown",
                 duration=round(duration_ms / 1000) if duration_ms else None,
                 requester=requester, requester_id=requester_id, song=title, artist=first, spotify=True)


async def fetch_tracks(session: aiohttp.ClientSession, url: str, limit: int, requester: str = "",
                       requester_id: int = 0) -> tuple[Optional[str], list[Track]]:
    """Returns (album/playlist name or None for a single track, tracks)."""
    match = SPOTIFY_URL.match(url.strip())
    if not match:
        raise SpotifyError("Link Spotify tidak dikenali.")
    kind, item_id = match.group(1).lower(), match.group(2)
    embed = f"https://open.spotify.com/embed/{kind}/{item_id}"
    try:
        async with session.get(embed, headers={"User-Agent": "Mozilla/5.0"}) as response:
            if response.status == 404:
                raise SpotifyError("Lagu atau playlist Spotify itu tidak ditemukan atau privat.")
            response.raise_for_status()
            html = await response.text()
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise SpotifyError("Spotify sedang tidak bisa dihubungi.") from exc
    try:
        data = _NEXT_DATA.search(html)
        entity = json.loads(data.group(1))["props"]["pageProps"]["state"]["data"]["entity"] if data else None
    except (KeyError, TypeError, ValueError):
        entity = None  # an unknown id still returns a page, just without the entity
    if not entity:
        raise SpotifyError("Lagu atau playlist Spotify itu tidak ditemukan atau privat.")

    if kind == "track":
        artists = ", ".join(a.get("name", "") for a in entity.get("artists") or [])
        return None, [_track(entity.get("name") or entity.get("title") or "", artists,
                             entity.get("duration"), requester, requester_id)]
    tracks = [_track(t["title"], t.get("subtitle") or "", t.get("duration"), requester, requester_id)
              for t in entity.get("trackList") or [] if t.get("title")]
    return entity.get("name") or entity.get("title"), tracks[:limit]
