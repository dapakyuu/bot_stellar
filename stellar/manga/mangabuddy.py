"""MangaBuddy source, in English. Its API lists titles and chapters; the complete
page list of a chapter is only in the chapter's web page."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Optional

from .mangadex import KINDS, Chapter, MangaError, one_per_number
from .web import ADULT_NAMES, BLOCKED_NAMES, Unavailable, WebChapter, WebManga, WebSource, image_url

API = "https://api.comizy.io"
SITE = "https://comizy.io"      # mangabuddy.com sends readers here
CANDIDATES = 12                 # search results whose rating is looked up
STATUS = {"ongoing": "Berjalan", "completed": "Tamat", "hiatus": "Hiatus", "cancelled": "Dihentikan"}
CHAPTER = re.compile(r"(?:vol(?:ume)?\.?\s*(?P<volume>\d+)\s*)?ch(?:apter|\.)\s*(?P<number>\d+(?:\.\d+)?)"
                     r"(?:\s*fixed|\s*v\d+)?\s*(?:[:-]\s+(?P<title>.+))?", re.I)
PATH = re.compile(r"[\w.~%-]{1,200}/[\w.~%-]{1,200}", re.ASCII)
PAGE_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def _names(items) -> list[str]:
    return [str(item.get("name") or "") if isinstance(item, dict) else str(item) for item in items or []]


def tag_names(data: dict) -> set[str]:
    names = {name.strip().lower() for key in ("genres", "themes", "tags", "formats", "demographics")
             for name in _names(data.get(key))}
    return names | ({"adult"} if data.get("is_adult") else set())


def parse_chapter(data: dict) -> Optional[WebChapter]:
    path = str(data.get("url") or "").lstrip("/")
    if not PATH.fullmatch(path):
        return None
    name = str(data.get("name") or "").strip()
    match = CHAPTER.fullmatch(name)
    return WebChapter(id=path, number=match["number"] if match else "",
                      title=(match["title"] or "") if match else name,
                      volume=(match["volume"] or "") if match else "", group="", readable_at="",
                      link=f"{SITE}/{path}")


def parse_pages(html: str) -> list[str]:
    match = PAGE_DATA.search(html)
    try:
        pages = json.loads(match[1])["props"]["pageProps"]["initialChapter"]["pages"] if match else None
    except (ValueError, KeyError, TypeError):
        pages = None
    if not isinstance(pages, list):
        raise MangaError("Format halaman MangaBuddy berubah.")
    return [str(page.get("url") or "") if isinstance(page, dict) else str(page) for page in pages]


class MangaBuddy(WebSource):
    PREFIX = "mangabuddy:"
    NAME = "MangaBuddy"
    LANG = "en"
    REFERER = SITE + "/"        # its image servers only answer readers of the site
    ID = re.compile(r"[A-Za-z0-9]{1,40}")

    async def _data(self, path: str, params: Optional[dict[str, str]] = None) -> dict:
        data = (await self._get(API + path, params)).get("data")
        if not isinstance(data, dict):
            raise MangaError("Format respons MangaBuddy berubah.")
        return data

    async def search(self, title: str, kind: Optional[str] = None, *, adult: bool = False) -> list[WebManga]:
        items = (await self._data("/titles/search", {"q": title[:200]})).get("items") or []
        ids = []
        for item in items:
            names = tag_names(item)
            if self.ID.fullmatch(str(item.get("id") or "")) and not names & BLOCKED_NAMES and (
                    adult or not names & ADULT_NAMES):
                ids.append(item["id"])
        # Results carry no rating, so each title is opened; those that may not be read here are dropped.
        found = await asyncio.gather(*(self.manga(self.PREFIX + i, adult=adult) for i in ids[:CANDIDATES]),
                                     return_exceptions=True)
        for problem in found:
            if isinstance(problem, BaseException) and not isinstance(problem, MangaError):
                raise problem
        titles = [m for m in found if isinstance(m, WebManga)]
        if not titles:
            for problem in found:
                if isinstance(problem, Unavailable):
                    raise problem
        return [m for m in titles if not kind or m.kind == kind][:10]

    async def _load_manga(self, key: str) -> tuple[WebManga, Optional[str], set[str]]:
        data = await self._data(f"/titles/{key}")
        data = data.get("title") if isinstance(data.get("title"), dict) else data
        kind = str((data.get("type") or {}).get("slug") or "")
        year = str(data.get("release_date") or "")[:4]
        return WebManga(
            id=self.PREFIX + key, title=data.get("name") or "Tanpa judul", kind=kind if kind in KINDS else "komik",
            status=STATUS.get(str(data.get("status") or "").lower(), ""), year=int(year) if year.isdigit() else None,
            description=re.sub(r"<[^>]+>", " ", data.get("summary") or ""), author=", ".join(_names(data.get("authors"))),
            tags=_names(data.get("genres")), cover=image_url(data.get("cover")),
            long_strip=kind in ("manhwa", "manhua"), source_name=self.NAME,
            link=f"{SITE}/{str(data.get('url') or '').lstrip('/')}"), data.get("content_rating"), tag_names(data)

    async def _load_chapters(self, key: str) -> list[Chapter]:
        items = (await self._data(f"/titles/{key}/chapters")).get("chapters") or []
        items.sort(key=lambda item: item.get("number") or 0)    # the site's own order, not the chapter number
        return one_per_number([c for c in map(parse_chapter, items) if c])

    async def _load_pages(self, chapter_id: str) -> list[str]:
        if not PATH.fullmatch(chapter_id):
            raise MangaError("Chapter itu tidak ada di MangaBuddy.")
        html = await self._get(f"{SITE}/{chapter_id}", text=True)
        return await asyncio.to_thread(parse_pages, html)
