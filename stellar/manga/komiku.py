"""Indonesian chapters listed on Komiku's public series pages."""
from __future__ import annotations

import asyncio
import json
import re
import time
from html import unescape
from urllib.parse import urlsplit

from .mangadex import KINDS, Chapter, MangaError, Pages
from .web import ADULT_NAMES, Unavailable, WebChapter, WebManga, WebSource, image_url

SITE = "https://komiku.to"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,249}")
CHAPTER = re.compile(r"([a-z0-9-]{1,250})-chapter-([0-9]+(?:[.-][0-9]+)?)")
INDEX_TTL = 6 * 3600
IMAGE_HOSTS = {"image.komiku.to", "img.mangaku.top", "img.komiku.org", "thumbnail.komiku.org"}


def _image_url(value: str) -> str:
    url = image_url(value)
    return url if urlsplit(url).netloc in IMAGE_HOSTS else ""


def _metadata(html: str, kind: str, url: str) -> dict:
    for raw in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("@type") == kind and item.get("url") == url:
            return item
    raise MangaError("Metadata Komiku tidak tersedia.")


def include_chapters(key: str, chapters: list[Chapter], paths: list[str]) -> list[Chapter]:
    """Only follow links to this series. Never mutate another reader's chapter list."""
    found = {c.id: c for c in chapters}
    for path in paths:
        match = CHAPTER.fullmatch(path)
        if match and match[1] == key and path not in found:
            found[path] = WebChapter(id=path, number=match[2].replace("-", "."), title="", volume="",
                                     group="", readable_at="", link=f"{SITE}/{path}")
    return sorted(found.values(), key=lambda c: float(c.number))


def parse_series(key: str, html: str):
    url = f"{SITE}/manga/{key}"
    data = _metadata(html, "ComicSeries", url)
    age = re.search(r"\bage_rating:(\d+)\b", html)
    if (not age or not isinstance(data.get("genre"), list) or not data["genre"]
            or "gated:false" not in html or not data.get("name")):
        raise MangaError("Judul Komiku ini tidak bisa dibuka di Stellar.")
    names = {str(g).strip().casefold() for g in data["genre"]}
    rating = "erotica" if int(age[1]) or names & ADULT_NAMES else "safe"
    kind = next((k for k in KINDS if f'href="/tipe/{k}"' in html), "komik")
    series = WebManga(id=Komiku.PREFIX + key, title=data["name"], kind=kind,
                      description=data.get("description") or "", tags=data["genre"],
                      cover=_image_url(data.get("image")), long_strip=kind in ("manhwa", "manhua"),
                      link=url, source_name=Komiku.NAME)
    # Long series show a window of chapters. Do not invent URLs for gaps or paid entries.
    listing = re.search(r"\bchapters:\[(.*?)\],chapterTotal:(\d+)", html, re.S)
    if not listing:
        raise MangaError("Daftar chapter Komiku tidak tersedia.")
    paths = []
    for entry in re.findall(r"\{[^{}]+\}", listing[1]):
        slug = re.search(r'slug:"(chapter-[0-9.-]+)"', entry)
        if not slug or "is_premium:false" not in entry:
            continue
        paths.append(f"{key}-{slug[1]}")
    paths.extend(re.findall(r'<a href="/([^"]+)"[^>]*data-track="read_first"', html))
    chapters = include_chapters(key, [], paths)
    if len(chapters) < int(listing[2]):
        series.status = f"Daftar sebagian · {listing[2]} chapter di situs"
    return series, rating, names, chapters


def parse_pages(path: str, html: str) -> list[str]:
    _metadata(html, "ComicIssue", f"{SITE}/{path}")
    if "gated:false" not in html or not re.search(r"pages:\{chapter_id:\d+,is_premium:false,", html):
        raise MangaError("Chapter Komiku ini tidak tersedia untuk dibaca.")
    urls = [_image_url(unescape(src)) for src in re.findall(
        r'<img\b[^>]*\bsrc="([^"]+)"[^>]*\balt="[^"]* gambar \d+"', html)]
    if not urls or not all(urls):
        raise MangaError("Gambar chapter Komiku tidak lengkap.")
    return urls


class Komiku(WebSource):
    PREFIX = "komiku:"
    NAME = "Komiku"
    LANG = "id"
    ID = SLUG

    def __init__(self, session):
        super().__init__(session)
        self._index_lock = asyncio.Lock()
        self._index: list[str] = []
        self._expires = 0.0

    async def _slugs(self) -> list[str]:
        # The public sitemap lists titles. Search locally, without crawling chapter maps.
        async with self._index_lock:
            if time.monotonic() >= self._expires:
                xml = await self._get(SITE + "/sitemap-comics-1.xml", text=True)
                slugs = re.findall(r"<loc>https://komiku\.to/manga/([a-z0-9-]{1,250})</loc>", xml)
                if not slugs:
                    raise MangaError("Indeks judul Komiku tidak tersedia.")
                self._index, self._expires = slugs, time.monotonic() + INDEX_TTL
            return self._index

    async def search(self, title: str, kind: str | None = None, *, adult: bool = False) -> list[WebManga]:
        query = re.sub("[^a-z0-9]+", "-", title.casefold()).strip("-")
        if not query:
            return []
        matches = [slug for slug in await self._slugs() if query in slug]
        matches.sort(key=lambda slug: (not slug.startswith(query), len(slug)))
        result = []
        for key in matches[:6]:
            try:
                manga = await self.manga(self.PREFIX + key, adult=adult)
            except Unavailable:
                if result:
                    break
                raise
            except MangaError:
                continue
            if not kind or manga.kind == kind:
                result.append(manga)
        return result

    async def _load_manga(self, key: str):
        html = await self._get(f"{SITE}/manga/{key}", text=True)
        series, rating, names, chapters = parse_series(key, html)
        self._keep(self._chapters, key, (time.monotonic(), chapters))
        return series, rating, names

    async def _load_chapters(self, key: str) -> list[Chapter]:
        return parse_series(key, await self._get(f"{SITE}/manga/{key}", text=True))[3]

    async def pages(self, chapter_id: str) -> Pages:
        match = CHAPTER.fullmatch(chapter_id)
        if not match:
            raise MangaError("Chapter Komiku tidak valid.")
        html = await self._get(f"{SITE}/{chapter_id}", text=True)
        pages = Pages(chapter_id, "", "", parse_pages(chapter_id, html))
        paths = re.findall(r'<link rel="(?:prev|next)" href="https://komiku\.to/([^"]+)"', html)
        pages.neighbors = include_chapters(match[1], [], paths)
        return pages
