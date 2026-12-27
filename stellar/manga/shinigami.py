"""Shinigami source, in Indonesian. It has no content ratings, so a title with an adult
genre counts as "erotica", one without any genre as unrated, and the rest as "safe"."""
from __future__ import annotations

import re
from typing import Optional

from .mangadex import KINDS, Chapter, MangaError
from .web import ADULT_NAMES, WebChapter, WebManga, WebSource, image_url, is_allowed

API = "https://api.shinigami.io"
SITE = "https://s1.shinigami.mx"    # sends readers to the address in use
STATUS = {1: "Berjalan", 2: "Tamat", 3: "Hiatus"}


def _names(data: dict, key: str) -> list[str]:
    return [str(item.get("name") or "") for item in (data.get("taxonomy") or {}).get(key) or []]


def tag_names(data: dict) -> set[str]:
    return {name.strip().lower() for key in data.get("taxonomy") or {} if key not in ("Author", "Artist")
            for name in _names(data, key)}


def rating(data: dict) -> Optional[str]:
    if not _names(data, "Genre"):
        return None
    return "erotica" if tag_names(data) & ADULT_NAMES else "safe"


class Shinigami(WebSource):
    PREFIX = "shinigami:"
    NAME = "Shinigami"
    LANG = "id"
    ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")

    async def search(self, title: str, kind: Optional[str] = None, *, adult: bool = False) -> list[WebManga]:
        params = {"q": title[:200], "offset": "0", "limit": "20", **({"format": kind} if kind else {})}
        out = []
        for data in (await self._get(API + "/v1/manga/list", params)).get("data") or []:
            names = tag_names(data)
            if self.ID.fullmatch(str(data.get("manga_id") or "")) and is_allowed(rating(data), names, adult):
                out.append(self._parse(data))
        return out[:10]

    def _parse(self, data: dict) -> WebManga:
        kind = next((name.lower() for name in _names(data, "Format") if name.lower() in KINDS), "komik")
        year = str(data.get("release_year") or "")
        return WebManga(
            id=self.PREFIX + data["manga_id"], title=data.get("title") or "Tanpa judul", kind=kind,
            status=STATUS.get(data.get("status") or 0, ""), year=int(year) if year.isdigit() and int(year) else None,
            description=data.get("description") or "", author=", ".join(_names(data, "Author")),
            tags=_names(data, "Genre"),
            cover=image_url(data.get("cover_portrait_url")) or image_url(data.get("cover_image_url")),
            long_strip=kind in ("manhwa", "manhua") or "long strip" in tag_names(data), source_name=self.NAME,
            link=f"{SITE}/series/{data['manga_id']}")

    async def _load_manga(self, key: str) -> tuple[WebManga, Optional[str], set[str]]:
        data = (await self._get(f"{API}/v1/manga/detail/{key}")).get("data")
        if not isinstance(data, dict) or data.get("manga_id") != key:
            raise MangaError("Judul itu tidak ada di Shinigami.")
        names = tag_names(data)
        return self._parse(data), rating(data), names

    async def _load_chapters(self, key: str) -> list[Chapter]:
        items, cursor = [], ""
        for _ in range(20):
            data = await self._get(f"{API}/v1/chapter/{key}/list",
                                   {"limit": "500", **({"cursor": cursor} if cursor else {})})
            items += data.get("data") or []
            meta = data.get("meta") or {}
            cursor = str(meta.get("next_cursor") or "")
            if not meta.get("has_next") or not cursor:
                break
        items = [c for c in items if self.ID.fullmatch(str(c.get("chapter_id") or ""))
                 and isinstance(c.get("chapter_number"), (int, float))]
        items.sort(key=lambda c: c["chapter_number"])
        return [WebChapter(id=c["chapter_id"], number=f"{c['chapter_number']:.10g}", title=c.get("chapter_title") or "",
                           volume="", group="", readable_at="", link=f"{SITE}/chapter/{c['chapter_id']}")
                for c in items]

    async def _load_pages(self, chapter_id: str) -> list[str]:
        if not self.ID.fullmatch(chapter_id):
            raise MangaError("Chapter itu tidak ada di Shinigami.")
        data = (await self._get(f"{API}/v1/chapter/detail/{chapter_id}")).get("data") or {}
        chapter = data.get("chapter") or {}
        return [f"{data.get('base_url')}{chapter.get('path')}{name}" for name in chapter.get("data") or []]
