"""Shared JSON GET helper for the HTTP lyric sources."""
from __future__ import annotations

import asyncio
from typing import Optional

import aiohttp

from ..models import LyricsError

USER_AGENT = "StellarDiscordBot/2.0 (+https://github.com/dapakyuu/bot_stellar)"


async def get_json(session: aiohttp.ClientSession, url: str, params: Optional[dict] = None,
                   allow_404: bool = False):
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    host = url.split("/")[2]
    try:
        async with session.get(url, params=params, headers=headers,
                               timeout=aiohttp.ClientTimeout(total=15)) as response:
            if allow_404 and response.status == 404:
                return None
            if not 200 <= response.status < 300:
                raise LyricsError(f"HTTP {response.status} dari {host}")
            return await response.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        raise LyricsError(f"Gagal menghubungi {host}") from exc
