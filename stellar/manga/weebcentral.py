"""Weeb Central's public English series, chapter list and reader fragments."""
from __future__ import annotations

import re
from html import unescape

from .mangadex import KINDS, Chapter, MangaError
from .web import ADULT_NAMES, Unavailable, WebChapter, WebManga, WebSource

SITE = "https://weebcentral.com"
ULID = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
IMAGE = re.compile(r"https://[a-z0-9-]+\.(?:compsci88\.com|planeptune\.us|lowee\.us)"
                   r"/(?:cover|manga)/[^?#\s]+(?:\?[^#\s]+)?")
STATUS = {"Complete": "Tamat", "Ongoing": "Berjalan", "Hiatus": "Hiatus", "Canceled": "Dihentikan"}


def _text(value: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", value)).split())


def parse_series(key: str, html: str):
    title = re.search(r"<h1\b[^>]*>(.*?)</h1>", html, re.S)
    fields = {label: _text(value) for label, value in re.findall(
        r"<strong>([^<:]+):\s*</strong>(.*?)</li>", html, re.S)}
    adult = fields.get("Adult Content")
    tags = [_text(tag) for tag in re.findall(r'href="[^"]+\?included_tag=[^"]+"[^>]*>(.*?)</a>', html)]
    if not title or not tags or adult not in ("Yes", "No") or f'href="{SITE}/series/{key}/' not in html:
        raise MangaError("Detail judul Weeb Central tidak lengkap.")
    names = {t.casefold() for t in tags}
    rating = "erotica" if adult == "Yes" or names & (ADULT_NAMES | {"ecchi"}) else "safe"
    year, kind = fields.get("Released", ""), fields.get("Type", "").lower()
    cover = re.search(r'property="og:image" content="([^"]+)"', html)
    description = re.search(r"<strong>Description</strong>\s*<p[^>]*>(.*?)</p>", html, re.S)
    manga = WebManga(id=WeebCentral.PREFIX + key, title=_text(title[1]), kind=kind if kind in KINDS else "komik",
                     status=STATUS.get(fields.get("Status"), ""), year=int(year) if year.isdigit() else None,
                     author=fields.get("Author(s)", ""), tags=tags, long_strip=kind in ("manhwa", "manhua"),
                     description=_text(description[1]) if description else "",
                     cover=cover[1] if cover and IMAGE.fullmatch(cover[1]) else "",
                     source_name=WeebCentral.NAME, link=f"{SITE}/series/{key}")
    return manga, rating, names


def parse_chapters(html: str) -> list[Chapter]:
    chapters = {}
    for key, body in re.findall(r'<a href="/chapters/([^"]+)"[^>]*>(.*?)</a>', html, re.S):
        label = re.search(r'<span class="">(.*?)</span>', body, re.S)
        if not ULID.fullmatch(key) or not label:
            continue
        text = _text(label[1])
        number = re.search(r"\d+(?:\.\d+)?", text)
        chapters[key] = WebChapter(id=key, number=number[0] if number else "", title="" if number else text,
                                   volume="", group="", readable_at="", link=f"{SITE}/chapters/{key}")
    return list(reversed(chapters.values()))  # newest first on the site, including extras


def parse_pages(html: str) -> list[str]:
    pages = []
    for tag in re.findall(r"<img\b[^>]+>", html):
        number = re.search(r'alt="Page (\d+)"', tag)
        if not number:
            continue
        src = re.search(r'\bsrc="([^"]+)"', tag)
        if not src or int(number[1]) != len(pages) + 1 or not IMAGE.fullmatch(src[1]):
            raise MangaError("Daftar halaman Weeb Central tidak lengkap.")
        pages.append(unescape(src[1]))
    return pages


class WeebCentral(WebSource):
    PREFIX = "weebcentral:"
    NAME = "Weeb Central"
    LANG = "en"
    REFERER = SITE + "/"
    ID = ULID

    async def search(self, title: str, kind: str | None = None, *, adult: bool = False) -> list[WebManga]:
        params = {"text": title[:200]}
        if not adult:
            params["adult"] = "False"
        if kind in KINDS:
            params["included_type"] = kind.capitalize()
        html = await self._get(SITE + "/search/data", params, text=True)
        keys = dict.fromkeys(re.findall(r'href="https://weebcentral\.com/series/([A-Z0-9]{26})/', html))
        if not keys and "No results found" not in html:
            raise Unavailable("Format pencarian Weeb Central berubah.")
        # Adult Content is only explicit on the detail page. Check before displaying a hit.
        found = []
        for key in list(keys)[:6]:
            try:
                manga = await self.manga(self.PREFIX + key, adult=adult)
            except Unavailable:
                if found:
                    break
                raise
            except MangaError:
                continue
            if not kind or manga.kind == kind:
                found.append(manga)
        return found

    async def _load_manga(self, key: str):
        return parse_series(key, await self._get(f"{SITE}/series/{key}", text=True))

    async def _load_chapters(self, key: str) -> list[Chapter]:
        return parse_chapters(await self._get(f"{SITE}/series/{key}/full-chapter-list", text=True))

    async def _load_pages(self, chapter_id: str) -> list[str]:
        if not ULID.fullmatch(chapter_id):
            raise MangaError("Chapter Weeb Central tidak valid.")
        html = await self._get(f"{SITE}/chapters/{chapter_id}/images", {"is_prev": "False"}, text=True)
        return parse_pages(html)
