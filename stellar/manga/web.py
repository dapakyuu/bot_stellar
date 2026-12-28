"""Shared base for manga sources read straight from their own website.

They offer the same methods as MangaDex, so the title page and the reader work with
all of them. Ids start with the source name, such as "mangabuddy:". Adult ratings
require an age-restricted channel.

Requests to one site are spaced out, titles and chapter lists are kept in memory, and
after a refusal nothing is sent for a while.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

import aiohttp

from .mangadex import HEADERS, MAX_IMAGE, RATINGS, Chapter, Manga, MangaError, Pages

log = logging.getLogger("stellar.manga")

SPACING = 0.3               # seconds between requests to one site
PAUSE = 10 * 60             # silence after a refusal
CACHE_TTL = 6 * 3600        # titles
CHAPTERS_TTL = 30 * 60
RENEW_AFTER = 60            # a fresh page list that fails is not asked for again
MAX_CACHED = 50             # titles
MAX_BODY = 8 * 1024 * 1024  # of an API answer or web page
ADULT_RATINGS = ("erotica", "pornographic")
BLOCKED_NAMES = {"loli", "lolicon", "shota", "shotacon"}
ADULT_NAMES = {"hentai", "adult", "smut", "mature", "erotica"}
PUBLIC_HOST = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", re.I)


class Unavailable(MangaError):
    """The site did not answer; it says nothing about the title."""


@dataclass
class WebManga(Manga):
    source_name: str = ""
    link: str = ""

    @property
    def url(self) -> str:
        return self.link

    @property
    def source(self) -> str:
        return self.source_name


@dataclass
class WebChapter(Chapter):
    link: str = ""

    @property
    def label(self) -> str:
        return super().label if self.number else "Ekstra"   # notices and side stories; the title tells which

    @property
    def url(self) -> str:
        return self.link


def is_allowed(rating: Optional[str], names: set[str], adult: bool = False) -> bool:
    """`names`: every genre, theme and tag of the title, in lower case."""
    if names & BLOCKED_NAMES:
        return False
    return (rating in RATINGS and not names & ADULT_NAMES) or (adult and rating in ADULT_RATINGS)


def image_url(url) -> str:
    """The link itself, or "" when it does not point to a public https server."""
    try:
        parts = urlsplit(str(url or ""))
        safe = parts.scheme == "https" and parts.port is None and PUBLIC_HOST.fullmatch(parts.hostname or "")
    except ValueError:
        return ""
    return str(url) if safe else ""


class WebSource:
    PREFIX = ""
    NAME = ""
    LANG = ""               # the only language this source carries
    REFERER = ""
    ID: re.Pattern[str]

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self._gate = asyncio.Lock()
        self._next = 0.0
        self._paused_until = 0.0
        self._titles: dict[str, tuple[float, WebManga]] = {}
        self._chapters: dict[str, tuple[float, list[Chapter]]] = {}
        self._loading: dict[str, asyncio.Lock] = {}     # two readers of one title share its requests

    # ---------------------------------------------------------- what each source fills in
    async def search(self, title: str, kind: Optional[str] = None, *, adult: bool = False) -> list[WebManga]:
        raise NotImplementedError

    async def _load_manga(self, key: str) -> tuple[WebManga, Optional[str], set[str]]:
        """The title, its content rating, and its tag names in lower case."""
        raise NotImplementedError

    async def _load_chapters(self, key: str) -> list[Chapter]:
        raise NotImplementedError

    async def _load_pages(self, chapter_id: str) -> list[str]:
        raise NotImplementedError

    # ---------------------------------------------------------- requests
    @property
    def headers(self) -> dict[str, str]:
        return {**HEADERS, **({"Referer": self.REFERER} if self.REFERER else {})}

    async def _get(self, url: str, params: Optional[dict[str, str]] = None, *, text: bool = False):
        refused = Unavailable(f"{self.NAME} sedang membatasi akses bot. Coba lagi sekitar 10 menit lagi, "
                              "atau baca langsung di situsnya.")
        async with self._gate:
            if time.monotonic() < self._paused_until:
                raise refused
            await asyncio.sleep(max(0.0, self._next - time.monotonic()))
            self._next = time.monotonic() + SPACING
        try:
            async with self.session.get(url, params=params, headers=self.headers,
                                        timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status in (403, 429):
                    self._paused_until = time.monotonic() + PAUSE
                    log.warning("%s refused %s with %s, pausing", self.NAME, resp.url.path, resp.status)
                    raise refused
                if resp.status == 404:
                    raise MangaError(f"Judul atau chapter itu tidak bisa dibuka dari {self.NAME}.")
                if resp.status != 200:
                    log.warning("%s %s answered %s", self.NAME, resp.url.path, resp.status)
                    raise Unavailable(f"{self.NAME} sedang bermasalah.")
                body = await self._read(resp, MAX_BODY, f"Respons {self.NAME} terlalu besar.")
                if text:
                    return body.decode("utf-8", "replace")
                data = await asyncio.to_thread(json.loads, body)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            log.warning("%s %s failed: %r", self.NAME, urlsplit(url).path, exc)
            raise Unavailable(f"{self.NAME} tidak bisa dihubungi.") from exc
        if not isinstance(data, dict):
            raise MangaError(f"Format respons {self.NAME} berubah.")
        return data

    @staticmethod
    async def _read(resp: aiohttp.ClientResponse, limit: int, problem: str) -> bytes:
        body = bytearray()
        async for chunk in resp.content.iter_chunked(64 * 1024):
            body += chunk
            if len(body) > limit:
                raise MangaError(problem)
        return bytes(body)

    @staticmethod
    def _keep(cache: dict, key: str, value) -> None:
        cache.pop(key, None)
        cache[key] = value
        while len(cache) > MAX_CACHED:
            cache.pop(next(iter(cache)))

    def _key(self, manga_id: str) -> str:
        key = manga_id.removeprefix(self.PREFIX)
        if not self.ID.fullmatch(key):
            raise MangaError(f"Judul itu tidak ada di {self.NAME}.")
        return key

    # ---------------------------------------------------------- titles
    async def manga(self, manga_id: str, *, adult: bool = False) -> WebManga:
        key = self._key(manga_id)
        async with self._loading.setdefault(key, asyncio.Lock()):
            loaded, manga = self._titles.get(key, (0.0, None))
            if manga is None or time.monotonic() - loaded > CACHE_TTL:
                manga, rating, names = await self._load_manga(key)
                manga.adult_only = rating in ADULT_RATINGS
                if not is_allowed(rating, names, adult):
                    if is_allowed(rating, names, True):
                        raise MangaError("Judul ini hanya bisa dibuka di kanal 18+.")
                    raise MangaError("Judul ini tidak bisa dibuka di Stellar.")
                self._keep(self._titles, key, (time.monotonic(), manga))
            if manga.adult_only and not adult:
                raise MangaError("Judul ini hanya bisa dibuka di kanal 18+.")
            return manga

    async def cover(self, manga: Manga) -> Optional[bytes]:
        try:
            return await self._image(manga.cover) if manga.cover else None
        except MangaError:
            return None

    # ---------------------------------------------------------- chapters
    async def chapters(self, manga_id: str, lang: str) -> list[Chapter]:
        if lang != self.LANG:
            return []
        key = self._key(manga_id)
        async with self._loading.setdefault(key, asyncio.Lock()):
            loaded, chapters = self._chapters.get(key, (0.0, []))
            if not chapters or time.monotonic() - loaded > CHAPTERS_TTL:
                chapters = await self._load_chapters(key)
                self._keep(self._chapters, key, (time.monotonic(), chapters))
            return chapters

    # ---------------------------------------------------------- pages
    async def pages(self, chapter_id: str) -> Pages:
        files = [url for url in map(image_url, await self._load_pages(chapter_id)) if url]
        if not files:
            raise MangaError("Chapter ini tidak punya halaman yang bisa dibaca.")
        return Pages(chapter_id, "", "", files)

    async def renew(self, pages: Pages) -> None:
        if time.monotonic() - pages.loaded < RENEW_AFTER:
            raise MangaError(f"Gambar halaman gagal dimuat dari {self.NAME}.")
        fresh = await self.pages(pages.chapter_id)
        pages.files, pages.loaded = fresh.files, fresh.loaded

    async def page(self, pages: Pages, index: int) -> bytes:
        if index >= len(pages.files):
            raise MangaError(f"Halaman itu sudah tidak ada di {self.NAME}.")
        return await self._image(pages.files[index])

    async def _image(self, url: str) -> bytes:
        if time.monotonic() < self._paused_until:
            raise Unavailable(f"{self.NAME} sedang membatasi akses bot. Coba lagi nanti.")
        body = b""
        try:
            # Redirects are not followed: only the address that was checked is opened.
            async with self.session.get(url, headers=self.headers, allow_redirects=False,
                                        timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status == 200:
                    body = await self._read(resp, MAX_IMAGE, "Gambar halaman terlalu besar.")
                elif resp.status == 429:
                    retry = resp.headers.get("Retry-After", "")
                    delay = int(retry) if retry.isascii() and retry.isdecimal() else PAUSE
                    self._paused_until = time.monotonic() + max(1, delay)
                    raise Unavailable(f"{self.NAME} sedang membatasi akses bot. Coba lagi nanti.")
                else:
                    log.info("%s image answered %s", self.NAME, resp.status)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            log.info("%s image failed: %r", self.NAME, exc)
        if not body:
            raise MangaError("Gambar halaman gagal dimuat.")
        return body
