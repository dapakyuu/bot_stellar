"""Comick catalog and publicly available reader data."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from ..http import JsonService, ServiceError
from .mangadex import LANGS, Chapter, MangaError, one_per_number
from .web import CHAPTERS_TTL, Unavailable, WebChapter, WebManga, WebSource, image_url, is_allowed

API = "https://api.comick.dev"
SITE = "https://comick.dev"
HEADERS = {"User-Agent": "StellarBot/1.0 (https://github.com/dapakyuu/bot_stellar)"}
HID = re.compile(r"[A-Za-z0-9_-]{1,40}")
SLUG = re.compile(r"[\w-]{1,180}", re.ASCII)
KINDS = {"jp": "manga", "kr": "manhwa", "zh": "manhua", "hk": "manhua", "tw": "manhua"}


@dataclass
class ComickTitle(WebManga):
    hid: str = ""


def _image_url(row) -> str:
    if isinstance(row, dict):
        key = row.get("b2key")
        if isinstance(key, str) and re.fullmatch(r"[\w-]{1,150}\.(?:png|jpe?g|webp|avif)", key, re.ASCII):
            return f"https://meo.comick.pictures/{key}"
        row = row.get("url")
    url = image_url(row)
    host = urlsplit(url).netloc
    return url if re.fullmatch(r"[a-z0-9-]+\.comick\.(?:pictures|dev)", host) else ""


def _tags(item: dict) -> set[str]:
    names = set()
    for genre in item.get("md_comic_md_genres") or item.get("genres") or []:
        if isinstance(genre, dict):
            genre = genre.get("md_genres") or genre
            if isinstance(genre, dict):
                genre = genre.get("name") or genre.get("slug")
        if isinstance(genre, str):
            names.add(genre.strip().casefold())
    return names


class Comick(WebSource):
    PREFIX = "comick:"
    NAME = "Comick"
    ID = SLUG

    def __init__(self, session):
        super().__init__(session)
        self.catalog = JsonService(session, self.NAME)

    @property
    def headers(self):
        return HEADERS

    def _parse(self, item: dict) -> ComickTitle:
        slug = item["slug"]
        kind = KINDS.get(item.get("country"), "komik")
        return ComickTitle(id=self.PREFIX + slug, title=item["title"], kind=kind, year=item.get("year"),
                           description=item.get("desc") or "", tags=sorted(_tags(item)), hid=item.get("hid") or "",
                           cover=_image_url((item.get("md_covers") or [None])[0]), source_name=self.NAME,
                           link=f"{SITE}/comic/{slug}", long_strip=kind in ("manhwa", "manhua"))

    async def search(self, title: str, kind: str | None = None, *, adult: bool = False) -> list[WebManga]:
        try:
            items = await self.catalog.request("GET", API + "/v1.0/search", headers=HEADERS,
                                               params={"q": title[:200], "limit": "12", "type": "comic"})
        except ServiceError as exc:
            raise Unavailable(str(exc)) from exc
        if not isinstance(items, list):
            raise MangaError("Format hasil pencarian Comick berubah.")
        return [self._parse(item) for item in items if isinstance(item, dict) and item.get("media_type") == "manga"
                and item.get("title") and SLUG.fullmatch(item.get("slug") or "")
                and (not kind or KINDS.get(item.get("country")) == kind)
                and is_allowed(item.get("content_rating"), _tags(item), adult)]

    async def _load_manga(self, key: str):
        try:
            item = (await self._get(f"{API}/comic/{key}")).get("comic")
        except MangaError as exc:
            raise Unavailable(str(exc)) from exc
        if (not isinstance(item, dict) or item.get("slug") != key or not item.get("title")
                or not HID.fullmatch(item.get("hid") or "") or not _tags(item)):
            raise Unavailable("Detail judul Comick tidak lengkap.")
        return self._parse(item), item.get("content_rating"), _tags(item)

    async def chapters(self, manga_id: str, lang: str) -> list[Chapter]:
        key = self._key(manga_id)
        cache_key = f"{key}:{lang}"
        async with self._loading.setdefault(key, asyncio.Lock()):
            _, manga = self._titles.get(key, (0, None))
            if not isinstance(manga, ComickTitle) or lang not in LANGS:
                return []
            loaded, chapters = self._chapters.get(cache_key, (0, []))
            if loaded and time.monotonic() - loaded < CHAPTERS_TTL:
                return chapters
            found, seen = [], set()
            count = 0
            for page in range(1, 51):
                data = await self._get(f"{API}/v1.0/comic/{manga.hid}/chapters",
                                       {"lang": lang, "page": str(page), "limit": "100"})
                items = data.get("chapters")
                if not isinstance(items, list):
                    raise Unavailable("Daftar chapter Comick tidak tersedia.")
                before = len(seen)
                count += len(items)
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    cid = item.get("hid") or ""
                    if not isinstance(cid, str) or not HID.fullmatch(cid) or cid in seen:
                        continue
                    seen.add(cid)
                    if (item.get("lang") != lang or item.get("is_locked") or item.get("is_premium")
                            or item.get("external_url")):
                        continue
                    group = item.get("group_name") or ""
                    found.append(WebChapter(id=cid, number=str(item["chap"]) if item.get("chap") is not None else "",
                                            title=item.get("title") or "", volume=str(item.get("vol") or ""),
                                            group=", ".join(map(str, group)) if isinstance(group, list) else str(group),
                                            readable_at="",
                                            link=f"{SITE}/comic/{key}/{cid}"))
                total = data.get("total")
                if len(seen) == before or (count >= total if isinstance(total, int) else len(items) < 100):
                    break
            chapters = one_per_number(sorted(found, key=lambda c: float(c.number)
                                      if re.fullmatch(r"\d+(?:\.\d+)?", c.number) else float("inf")))
            self._keep(self._chapters, cache_key, (time.monotonic(), chapters))
            return chapters

    async def _load_pages(self, chapter_id: str) -> list[str]:
        if not HID.fullmatch(chapter_id):
            raise MangaError("Chapter Comick tidak valid.")
        chapter = (await self._get(f"{API}/chapter/{chapter_id}")).get("chapter") or {}
        if (not isinstance(chapter, dict) or chapter.get("hid") != chapter_id or chapter.get("is_locked")
                or chapter.get("is_premium") or chapter.get("external_url")):
            raise MangaError("Chapter Comick ini tidak tersedia.")
        urls = [_image_url(page) for page in chapter.get("md_images") or []]
        if not urls or not all(urls):
            raise MangaError("Gambar Comick tidak tersedia. Pilih sumber lain.")
        return urls
