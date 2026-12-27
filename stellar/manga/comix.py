"""Comix source, through a self-hosted comixapi (https://github.com/itznan/comixapi).

It offers the same methods as MangaDex, so the title page and the reader work with
both. Ids start with "comix:". Adult ratings require an age-restricted channel,
and releases marked official are skipped.

Comix refuses a client that asks for too much, so requests run one at a time, chapter
lists are kept in memory, and after a 403 nothing is sent for a while. Chapter lists
and pages can ask for a captcha while the rest still works, so they pause on their own.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Optional

import aiohttp

from .mangadex import (KINDS, MAX_IMAGE, RATINGS, Chapter, Manga, MangaError, Pages, one_per_number)

log = logging.getLogger("stellar.manga")

PREFIX = "comix:"
SITE = "https://comix.li"
SPACING = 3                 # seconds between requests; comixapi turns each into about three to Comix
PAUSE = 10 * 60             # silence after a 403
CACHE_TTL = 6 * 3600
RENEW_AFTER = 60            # a fresh page list that fails is not asked for again
MAX_CACHED = 50             # titles
SLUG = re.compile(r"[\w-]{1,180}", re.ASCII)
ADULT_RATINGS = ("erotica", "pornographic")
BLOCKED_NAMES = {"loli", "lolicon", "shota", "shotacon"}
ADULT_NAMES = {"hentai", "adult", "smut", "mature", "erotica"}
STATUS = {"releasing": "Berjalan", "finished": "Tamat", "on_hiatus": "Hiatus", "discontinued": "Dihentikan"}


@dataclass
class ComixManga(Manga):
    @property
    def url(self) -> str:
        return f"{SITE}/title/{self.id.removeprefix(PREFIX)}"

    @property
    def source(self) -> str:
        return "Comix"


@dataclass
class ComixChapter(Chapter):
    path: str = ""

    @property
    def url(self) -> str:
        return SITE + self.path


def is_allowed(data: dict, adult: bool = False) -> bool:
    names = {str(tag.get("title") or "").strip().lower()
             for key in ("genres", "tags", "formats", "demographics") for tag in data.get(key) or []}
    if names & BLOCKED_NAMES:
        return False
    rating = data.get("contentRating")
    return (rating in RATINGS and not names & ADULT_NAMES) or (adult and rating in ADULT_RATINGS)


def _names(items) -> str:
    return ", ".join(str(item.get("title") or "") for item in items or [])


def parse_manga(slug: str, data: dict) -> ComixManga:
    kind = str(data.get("type") or "")
    cover = str((data.get("poster") or {}).get("medium") or "")
    return ComixManga(
        id=PREFIX + slug, title=data.get("title") or "Tanpa judul", kind=kind if kind in KINDS else "komik",
        status=STATUS.get(data.get("status") or "", ""), year=data.get("year"),
        description=data.get("synopsis") or "", author=_names(data.get("authors")),
        tags=[str(tag.get("title") or "") for tag in data.get("genres") or []],
        cover=SITE + cover if cover.startswith("/") else cover if cover.startswith("https://") else "",
        long_strip="long strip" in _names(data.get("formats")).lower(),
        adult_only=data.get("contentRating") in ADULT_RATINGS)


def parse_chapter(data: dict) -> ComixChapter:
    number = data.get("number")
    path = str(data.get("url") or "")
    return ComixChapter(
        id=str(data["id"]), number=f"{number:g}" if isinstance(number, (int, float)) else str(number or ""),
        title=data.get("name") or "", volume="", readable_at="",
        group=(data.get("group") or {}).get("name") or "", path=path if path.startswith("/title/") else "/")


class Comix:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self.base = os.getenv("COMIX_API_URL", "").strip().rstrip("/")
        self._gate = asyncio.Lock()
        self._next = 0.0
        self._paused_until = 0.0
        self._reading_paused_until = 0.0    # chapter lists and pages only
        # slug -> (time of the first page, page number -> releases, number of pages)
        self._chapters: dict[str, tuple[float, dict[int, list[dict]], int]] = {}
        self._titles: dict[str, tuple[float, ComixManga]] = {}
        self._loading: dict[str, asyncio.Lock] = {}     # two readers of one title share its requests

    async def _get(self, path: str, **params) -> dict:
        if not self.base:
            raise MangaError("Admin belum mengatur COMIX_API_URL untuk bot ini.")
        reading = path.endswith(("/chapters", "/read"))
        async with self._gate:
            if time.monotonic() < max(self._paused_until, self._reading_paused_until if reading else 0.0):
                raise MangaError("Comix sedang membatasi akses bot. Coba lagi sekitar 10 menit lagi, "
                                 "atau baca langsung di situsnya.")
            await asyncio.sleep(max(0.0, self._next - time.monotonic()))
            try:
                async with self.session.get(self.base + path, params=params,
                                            timeout=aiohttp.ClientTimeout(total=45)) as resp:
                    if resp.status in (403, 429):
                        if reading:
                            self._reading_paused_until = time.monotonic() + PAUSE
                        else:
                            self._paused_until = time.monotonic() + PAUSE
                        log.warning("Comix refused %s with %s, pausing", path, resp.status)
                        raise MangaError("Comix sedang membatasi akses bot. Coba lagi sekitar 10 menit lagi, "
                                         "atau baca langsung di situsnya.")
                    if resp.status == 404:
                        raise MangaError("Judul atau chapter itu tidak bisa dibuka dari Comix.")
                    if resp.status != 200:
                        log.warning("Comix %s answered %s", path, resp.status)
                        raise MangaError("Layanan Comix sedang bermasalah.")
                    data = await resp.json()
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                log.warning("Comix %s failed: %r", path, exc)
                raise MangaError("Layanan Comix tidak bisa dihubungi.") from exc
            finally:
                self._next = time.monotonic() + SPACING
        if not isinstance(data, dict):
            raise MangaError("Format respons Comix berubah.")
        return data

    # ---------------------------------------------------------- titles
    async def search(self, title: str, kind: Optional[str] = None, *, adult: bool = False) -> list[ComixManga]:
        ratings = RATINGS + ADULT_RATINGS if adult else RATINGS
        params = {"q": title[:200], "limit": "10", "sfw": "false" if adult else "true",
                  "content_rating[]": list(ratings)}
        if kind:
            params["type"] = kind
        data = await self._get("/api/manga/search", **params)
        return [ComixManga(id=PREFIX + item["id"], title=item["title"],
                           kind=item.get("type") if item.get("type") in KINDS else "komik",
                           status=STATUS.get(item.get("status") or "", ""))
                for item in data.get("results") or []
                if item.get("title") and SLUG.fullmatch(str(item.get("id") or ""))
                and (item.get("contentRating") or item.get("content_rating")) in (*ratings, None)][:10]

    async def manga(self, manga_id: str, *, adult: bool = False) -> ComixManga:
        slug = manga_id.removeprefix(PREFIX)
        if not SLUG.fullmatch(slug):
            raise MangaError("Judul itu tidak ada di Comix.")
        async with self._loading.setdefault(slug, asyncio.Lock()):
            loaded, manga = self._titles.get(slug, (0.0, None))
            if manga and time.monotonic() - loaded < CACHE_TTL:
                if manga.adult_only and not adult:
                    raise MangaError("Judul ini hanya bisa dibuka di kanal 18+.")
                return manga
            data = (await self._get(f"/api/manga/{slug}", sfw="false" if adult else "true")).get("metadata") or {}
            if not is_allowed(data, adult):
                raise MangaError("Judul ini tidak bisa dibuka di Stellar.")
            manga = parse_manga(slug, data)
            self._keep(self._titles, slug, (time.monotonic(), manga))
            return manga

    @staticmethod
    def _keep(cache: dict, key: str, value) -> None:
        cache.pop(key, None)
        cache[key] = value
        while len(cache) > MAX_CACHED:
            cache.pop(next(iter(cache)))

    async def cover(self, manga: Manga) -> Optional[bytes]:
        try:
            return await self._image(manga.cover) if manga.cover else None
        except MangaError:
            return None

    # ---------------------------------------------------------- chapters
    async def chapters(self, manga_id: str, lang: str) -> list[Chapter]:
        slug = manga_id.removeprefix(PREFIX)
        if lang != "en":        # Comix only carries English
            return []
        async with self._loading.setdefault(slug, asyncio.Lock()):
            pages = await self._releases(slug, lang)
        releases = [c for number in sorted(pages) for c in pages[number]
                    if c.get("id") and c.get("language") == lang and not c.get("isOfficial")]
        found = one_per_number([parse_chapter(c) for c in releases])
        return sorted(found, key=lambda c: float(c.number) if c.number else 0.0)

    async def _releases(self, slug: str, lang: str) -> dict[int, list[dict]]:
        started, pages, last = self._chapters.get(slug, (0.0, {}, 1))
        if time.monotonic() - started > CACHE_TTL or not pages:
            started, pages, last = time.monotonic(), {}, 1
        page = 1
        while page <= last:     # pages already loaded are kept, so a retry goes on where it stopped
            if page not in pages:
                data = await self._get(f"/api/manga/{slug}/chapters", lang=lang, limit="100", page=str(page))
                pages[page] = data.get("chapters") or []
                last = int((data.get("pagination") or {}).get("last_page") or 1)
                self._keep(self._chapters, slug, (started, pages, last))
            page += 1
        return pages

    # ---------------------------------------------------------- pages
    async def pages(self, chapter_id: str) -> Pages:
        data = await self._get("/api/manga/read", chapterId=chapter_id)
        files = [str(image.get("url") or "").removeprefix("/api/image?url=") for image in data.get("images") or []]
        files = [url for url in files if url.startswith("https://")]
        if not files:
            raise MangaError("Chapter ini tidak punya halaman yang bisa dibaca.")
        return Pages(chapter_id, "", "", files)

    async def renew(self, pages: Pages) -> None:
        if time.monotonic() - pages.loaded < RENEW_AFTER:
            raise MangaError("Gambar halaman gagal dimuat dari Comix.")
        fresh = await self.pages(pages.chapter_id)
        pages.files, pages.loaded = fresh.files, fresh.loaded

    async def page(self, pages: Pages, index: int) -> bytes:
        if index >= len(pages.files):
            raise MangaError("Halaman itu sudah tidak ada di Comix.")
        return await self._image(pages.files[index])

    async def _image(self, url: str) -> bytes:
        """Through comixapi's image proxy, which refuses private addresses."""
        body = bytearray()
        try:
            async with self.session.get(f"{self.base}/api/image", params={"url": url}) as resp:
                if resp.status == 200:
                    async for chunk in resp.content.iter_chunked(64 * 1024):
                        body += chunk
                        if len(body) > MAX_IMAGE:
                            raise MangaError("Gambar halaman terlalu besar.")
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            log.info("Comix image failed: %r", exc)
            body.clear()
        if not body:
            raise MangaError("Gambar halaman gagal dimuat.")
        return bytes(body)
