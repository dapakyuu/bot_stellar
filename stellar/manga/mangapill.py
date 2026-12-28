"""English manga from MangaPill's public search, series and chapter pages."""
from __future__ import annotations

import re
import time
from html import unescape

from .mangadex import KINDS, Chapter, MangaError
from .web import ADULT_NAMES, WebChapter, WebManga, WebSource, is_allowed

SITE = "https://mangapill.com"
SERIES = re.compile(r"[0-9]+/[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,240}")
CHAPTER = re.compile(r"([0-9]+)-[0-9]+/[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,260}")
IMAGE = re.compile(r"https://cdn\.readdetectiveconan\.com/file/mangap(?:ill)?/[\w./-]+(?:\?[\w=&.-]+)?", re.ASCII)
STATUS = {"publishing": "Berjalan", "finished": "Tamat", "on hiatus": "Hiatus", "discontinued": "Dihentikan"}


def _rating(tags: list[str]) -> tuple[str | None, set[str]]:
    names = {tag.strip().casefold() for tag in tags if tag.strip()}
    if not names:
        return None, names
    return ("erotica" if names & (ADULT_NAMES | {"ecchi"}) else "safe"), names


def _text(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _image(src: str) -> str:
    url = unescape(src)
    return url if IMAGE.fullmatch(url) and "/../" not in url else ""


def parse_search(html: str, kind: str | None, adult: bool) -> list[WebManga]:
    # Each result has two links to the same series, one for the cover and one for the title.
    parts = re.split(r'<a\b[^>]*href="/manga/([^"]+)"[^>]*>', html)
    if len(parts) == 1 and "no results found" not in html.casefold():
        raise MangaError("Format hasil pencarian MangaPill berubah.")
    results = {}
    for key, card in zip(parts[1::2], parts[2::2]):
        if not SERIES.fullmatch(key):
            continue
        title = re.match(r"\s*<div\b[^>]*>(.*?)</div>", card, re.S)
        if not title:
            continue
        fields = re.findall(r'<div class="[^"]*\bbg-(?:purple|orange|green)-\d+[^"]*">([^<]+)</div>', card)
        tags = re.findall(r'<div class="[^"]*\bbg-card\b[^"]*">([^<]+)</div>', card)
        rating, names = _rating(tags)
        if not fields or fields[0] == "novel" or not is_allowed(rating, names, adult):
            continue
        media = fields[0] if fields[0] in KINDS else "manga"
        name = _text(title[1])
        if not name or (kind and media != kind):
            continue
        results[key] = WebManga(id=MangaPill.PREFIX + key, title=name, kind=media, source_name=MangaPill.NAME,
                                status=STATUS.get(fields[-1], ""), link=f"{SITE}/manga/{key}")
    return list(results.values())


def parse_chapters(key: str, html: str) -> list[Chapter]:
    found = {}
    for path, number in re.findall(r'href="/chapters/([^"]+)"[^>]*>\s*Chapter\s+(\d+(?:\.\d+)?)\s*</a>', html):
        match = CHAPTER.fullmatch(path)
        if match and match[1] == key.split("/", 1)[0]:
            found[path] = WebChapter(id=path, number=number, title="", volume="", group="", readable_at="",
                                     link=f"{SITE}/chapters/{path}")
    return sorted(found.values(), key=lambda chapter: float(chapter.number))


def parse_pages(path: str, html: str) -> list[str]:
    if f'rel="canonical" href="{SITE}/chapters/{path}"' not in html:
        raise MangaError("Chapter MangaPill tidak sesuai.")
    pages = []
    for tag in re.findall(r'<img\b[^>]*class="js-page"[^>]*>', html):
        src = re.search(r'data-src="([^"]+)"', tag)
        if not src or not (url := _image(src[1])):
            raise MangaError("Gambar chapter MangaPill tidak lengkap.")
        pages.append(url)
    if not pages:
        raise MangaError("Halaman chapter MangaPill tidak tersedia.")
    return pages


class MangaPill(WebSource):
    PREFIX = "mangapill:"
    NAME = "MangaPill"
    LANG = "en"
    REFERER = SITE + "/"
    ID = SERIES

    async def search(self, title: str, kind: str | None = None, *, adult: bool = False) -> list[WebManga]:
        html = await self._get(SITE + "/search", {"q": title[:200]}, text=True)
        return parse_search(html, kind, adult)

    async def _load_manga(self, key: str):
        url = f"{SITE}/manga/{key}"
        html = await self._get(url, text=True)
        title = re.search(r"<h1\b[^>]*>(.*?)</h1>", html, re.S)
        if not title or f'rel="canonical" href="{url}"' not in html:
            raise MangaError("Detail judul MangaPill tidak tersedia.")
        fields = dict(re.findall(r"<label[^>]*>([^<]+)</label>\s*<div>([^<]+)</div>", html))
        if fields.get("Type") == "novel":
            raise MangaError("Judul ini berupa novel.")
        kind = fields.get("Type", "manga")
        tags = re.findall(r'href="/search\?genre=[^"]+">([^<]+)</a>', html)
        rating, names = _rating(tags)
        cover = re.search(r'property="og:image" content="([^"]+)"', html)
        summary = re.search(r'<p class="text-sm text--secondary">(.*?)</p>', html, re.S)
        year = fields.get("Year", "")
        manga = WebManga(id=self.PREFIX + key, title=_text(title[1]), kind=kind if kind in KINDS else "manga",
                         status=STATUS.get(fields.get("Status"), ""), year=int(year) if year.isdigit() else None,
                         description=_text(summary[1]) if summary else "", tags=tags,
                         cover=_image(cover[1]) if cover else "", source_name=self.NAME, link=url)
        self._keep(self._chapters, key, (time.monotonic(), parse_chapters(key, html)))
        return manga, rating, names

    async def _load_chapters(self, key: str) -> list[Chapter]:
        return parse_chapters(key, await self._get(f"{SITE}/manga/{key}", text=True))

    async def _load_pages(self, chapter_id: str) -> list[str]:
        if not CHAPTER.fullmatch(chapter_id):
            raise MangaError("Chapter MangaPill tidak valid.")
        return parse_pages(chapter_id, await self._get(f"{SITE}/chapters/{chapter_id}", text=True))
