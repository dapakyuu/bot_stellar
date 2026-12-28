"""MangaDex API client: search, details, chapters and page images.

Only "safe" and "suggestive" titles are ever returned, and titles tagged Loli or
Shota are dropped. The check runs on every title loaded, not only on searches.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

import aiohttp

log = logging.getLogger("stellar.manga")

API = "https://api.mangadex.org"
SITE = "https://mangadex.org"
HEADERS = {"User-Agent": "StellarBot/1.0"}
RATINGS = ("safe", "suggestive")
BLOCKED_TAGS = {"2d1f5d56-a1e5-4d0d-a961-2193588b08ec",   # Loli
                "ddefd648-5140-4e5f-ba18-4eca4071d19b"}   # Shota
LONG_STRIP = "3e2b8dae-350e-4ab8-a8ce-016e844b9f0d"
LANGS = {"id": "🇮🇩 Indonesia", "en": "🇬🇧 Inggris"}         # first one with chapters is the default
ANY_LANG = "+".join(LANGS)   # followed before any chapter exists: watch every language
KINDS = {"manga": ("ja",), "manhwa": ("ko",), "manhua": ("zh", "zh-hk")}
ICONS = {"manga": "🇯🇵", "manhwa": "🇰🇷", "manhua": "🇨🇳"}
STATUS = {"ongoing": "Berjalan", "completed": "Tamat", "hiatus": "Hiatus", "cancelled": "Dihentikan"}
SPACING = 0.25              # seconds between API calls (the limit is 5 per second)
PAGE_URL_TTL = 13 * 60      # image server links are valid for 15 minutes
MAX_IMAGE = 20 * 1024 * 1024


class MangaError(Exception):
    """A message for the user."""


@dataclass
class Manga:
    id: str
    title: str
    kind: str
    status: str = ""
    year: Optional[int] = None
    description: str = ""
    author: str = ""
    tags: list[str] = field(default_factory=list)
    cover: str = ""
    long_strip: bool = False
    official: list[tuple[str, str]] = field(default_factory=list)   # (label, url)
    readable: bool = True   # search results: has chapters in one of LANGS
    adult_only: bool = False

    @property
    def url(self) -> str:
        return f"{SITE}/title/{self.id}"

    @property
    def source(self) -> str:
        return "MangaDex"

    @property
    def badge(self) -> str:
        return f"{ICONS.get(self.kind, '📖')} {self.kind.capitalize()}"


@dataclass
class Chapter:
    id: str
    number: str             # "" for a oneshot
    title: str
    volume: str
    group: str
    readable_at: str
    show_volume: bool = False   # numbering restarts in every volume

    @property
    def label(self) -> str:
        volume = f"Vol. {self.volume} " if self.show_volume and self.volume else ""
        return f"{volume}Ch. {self.number}" if self.number else "Oneshot"

    @property
    def url(self) -> str:
        return f"{SITE}/chapter/{self.id}"


@dataclass
class Pages:
    chapter_id: str
    base: str
    hash: str
    files: list[str]
    loaded: float = field(default_factory=time.monotonic)
    neighbors: list[Chapter] = field(default_factory=list)  # sources with a partial series index

    @property
    def expired(self) -> bool:
        return time.monotonic() - self.loaded > PAGE_URL_TTL


def is_allowed(data: dict) -> bool:
    attrs = data.get("attributes") or {}
    return (attrs.get("contentRating") in RATINGS
            and not BLOCKED_TAGS & {tag.get("id") for tag in attrs.get("tags") or []})


def _pick(texts: dict, *langs: str) -> str:
    return next((texts[lang] for lang in langs if texts.get(lang)), next(iter(texts.values()), ""))


def _related(data: dict, kind: str) -> list[dict]:
    return [r["attributes"] for r in data.get("relationships") or []
            if r.get("type") == kind and r.get("attributes")]


def parse_manga(data: dict) -> Manga:
    attrs = data["attributes"]
    title = attrs.get("title") or {}
    english = title.get("en") or next((alt["en"] for alt in attrs.get("altTitles") or [] if alt.get("en")), "")
    lang = attrs.get("originalLanguage") or ""
    tags = attrs.get("tags") or []
    links = attrs.get("links") or {}
    covers = _related(data, "cover_art")
    return Manga(
        id=data["id"],
        title=english or _pick(title) or "Tanpa judul",
        kind=next((kind for kind, langs in KINDS.items() if lang in langs), "komik"),
        status=STATUS.get(attrs.get("status") or "", ""),
        year=attrs.get("year"),
        description=_pick(attrs.get("description") or {}, "id", "en"),
        author=", ".join(dict.fromkeys(a.get("name") or "" for a in _related(data, "author")).keys()),
        tags=[_pick(t["attributes"]["name"], "en") for t in tags],
        cover=covers[0].get("fileName") or "" if covers else "",
        long_strip=any(t["id"] == LONG_STRIP for t in tags),
        official=[(label, links[key]) for key, label in (("engtl", "Resmi (Inggris)"), ("raw", "Resmi (asli)"))
                  if str(links.get(key) or "").startswith("https://") and len(links[key]) <= 500])


def parse_chapter(data: dict) -> Chapter:
    attrs = data["attributes"]
    return Chapter(id=data["id"], number=attrs.get("chapter") or "", title=attrs.get("title") or "",
                   volume=attrs.get("volume") or "",
                   group=" & ".join(g.get("name") or "" for g in _related(data, "scanlation_group")),
                   readable_at=attrs.get("readableAt") or "")


def one_per_number(chapters: list[Chapter]) -> list[Chapter]:
    """Several groups may translate one chapter: keep the group that translated the most."""
    size = Counter(c.group for c in chapters)
    volumes: dict[tuple[str, str], set[str]] = {}
    for c in chapters:
        if c.number and c.volume:
            volumes.setdefault((c.group, c.number), set()).add(c.volume)
    # One group using a number in several volumes means "Vol. 2 Ch. 1" is not a repeat of "Vol. 1 Ch. 1".
    # A few cases are just corrected uploads.
    if sum(len(v) > 1 for v in volumes.values()) >= 3:
        for c in chapters:
            c.show_volume = True
        chapters = sorted(chapters, key=lambda c: (_number(c.volume), _number(c.number)))
    best: dict[str, Chapter] = {}
    for chapter in chapters:
        key = (chapter.label if chapter.number else "") or chapter.id
        if key not in best or size[chapter.group] > size[best[key].group]:
            best[key] = chapter
    return list(best.values())


def _number(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return float("inf")     # no volume yet: the newest chapters


def lang_name(lang: str) -> str:
    return " / ".join(LANGS.get(part, part) for part in lang.split("+"))


class MangaDex:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self._gate = asyncio.Lock()
        self._next = 0.0
        self._reports: set[asyncio.Task] = set()

    async def _get(self, path: str, params: list[tuple[str, str]] = []) -> dict:
        for attempt in range(2):
            async with self._gate:
                await asyncio.sleep(max(0.0, self._next - time.monotonic()))
                self._next = time.monotonic() + SPACING
            try:
                async with self.session.get(API + path, params=params, headers=HEADERS) as resp:
                    if resp.status == 429 and not attempt:
                        await asyncio.sleep(2)
                        continue
                    if resp.status == 404:
                        raise MangaError("Judul atau chapter itu sudah tidak ada di MangaDex.")
                    if resp.status != 200:
                        log.warning("MangaDex %s answered %s", path, resp.status)
                        raise MangaError("MangaDex sedang bermasalah.")
                    return await resp.json()
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                log.warning("MangaDex %s failed: %r", path, exc)
                raise MangaError("MangaDex tidak bisa dihubungi.") from exc
        raise MangaError("MangaDex sedang sibuk.")

    # ---------------------------------------------------------- titles
    async def _titles(self, params: list[tuple[str, str]]) -> list[Manga]:
        params = params + [("contentRating[]", r) for r in RATINGS] + [("excludedTags[]", t) for t in BLOCKED_TAGS]
        params += [("excludedTagsMode", "OR")]
        data = await self._get("/manga", params)
        return [parse_manga(m) for m in data.get("data") or [] if is_allowed(m)]

    async def search(self, title: str, kind: Optional[str] = None, lang: str | None = None) -> list[Manga]:
        """Best matches, each marked with whether it can be read here."""
        base = [("title", title[:200]), ("limit", "10"), ("order[relevance]", "desc")]
        base += [("originalLanguage[]", lang) for lang in KINDS.get(kind or "", ())]
        langs = (lang,) if lang else tuple(LANGS)
        readable = [("hasAvailableChapters", "true")] + [("availableTranslatedLanguage[]", code) for code in langs]
        found, can_read = await asyncio.gather(self._titles(base), self._titles(base + readable))
        ids, known = {m.id for m in can_read}, {m.id for m in found}
        out = (found + [m for m in can_read if m.id not in known])[:15]
        # MangaDex also counts chapters that only link to official sites, so look at the chapters themselves.
        checks = await asyncio.gather(*(self._has_chapters(m.id, langs) for m in out if m.id in ids))
        ids = {manga_id for manga_id, ok in checks if ok}
        for manga in out:
            manga.readable = manga.id in ids
        return out

    async def _has_chapters(self, manga_id: str, langs: tuple[str, ...]) -> tuple[str, bool]:
        try:
            feed = await self._feed(manga_id, langs, ("order[readableAt]", "desc"), 10)
        except MangaError:
            return manga_id, False
        return manga_id, bool(self._usable(feed))

    async def manga(self, manga_id: str) -> Manga:
        data = (await self._get(f"/manga/{manga_id}", [("includes[]", "cover_art"), ("includes[]", "author")]))["data"]
        if not is_allowed(data):
            raise MangaError("Judul ini tidak bisa dibuka di Stellar.")
        return parse_manga(data)

    async def many(self, ids: list[str]) -> list[Manga]:
        out = []
        for start in range(0, len(ids), 100):
            part = ids[start:start + 100]
            out += await self._titles([("limit", "100")] + [("ids[]", i) for i in part])
        return out

    async def cover(self, manga: Manga) -> Optional[bytes]:
        if not manga.cover:
            return None
        try:
            return await self._download(f"https://uploads.mangadex.org/covers/{manga.id}/{manga.cover}.256.jpg")
        except MangaError:
            return None

    # ---------------------------------------------------------- chapters
    async def _feed(self, manga_id: str, langs: tuple[str, ...], order: tuple[str, str], limit: int,
                    offset: int = 0) -> dict:
        return await self._get(f"/manga/{manga_id}/feed", [
            *(("translatedLanguage[]", lang) for lang in langs), ("limit", str(limit)), ("offset", str(offset)), order,
            ("includeExternalUrl", "0"), ("includeEmptyPages", "0"), ("includeFuturePublishAt", "0"),
            ("includes[]", "scanlation_group"), *(("contentRating[]", r) for r in RATINGS)])

    @staticmethod
    def _usable(feed: dict) -> list[Chapter]:
        return [parse_chapter(c) for c in feed.get("data") or [] if not c["attributes"].get("isUnavailable")]

    async def chapters(self, manga_id: str, lang: str) -> list[Chapter]:
        out: list[Chapter] = []
        for offset in range(0, 10000, 500):
            feed = await self._feed(manga_id, (lang,), ("order[chapter]", "asc"), 500, offset)
            out += self._usable(feed)
            if offset + 500 >= (feed.get("total") or 0):
                break
        return one_per_number(out)

    async def newest(self, manga_id: str, lang: str) -> list[Chapter]:
        """The last 100 uploads, newest first, including repeats by other groups."""
        return self._usable(await self._feed(manga_id, tuple(lang.split("+")), ("order[readableAt]", "desc"), 100))

    # ---------------------------------------------------------- pages
    async def pages(self, chapter_id: str) -> Pages:
        data = await self._get(f"/at-home/server/{chapter_id}")
        chapter = data.get("chapter") or {}
        files = chapter.get("dataSaver") or []
        if not files:
            raise MangaError("Chapter ini tidak punya halaman yang bisa dibaca.")
        return Pages(chapter_id, data["baseUrl"], chapter["hash"], files)

    async def renew(self, pages: Pages) -> None:
        """New image links for the same chapter."""
        fresh = await self.pages(pages.chapter_id)
        pages.base, pages.hash, pages.files, pages.loaded = fresh.base, fresh.hash, fresh.files, fresh.loaded

    async def page(self, pages: Pages, index: int) -> bytes:
        return await self._download(f"{pages.base}/data-saver/{pages.hash}/{pages.files[index]}")

    async def _download(self, url: str) -> bytes:
        started = time.monotonic()
        body, cached = b"", False
        try:
            async with self.session.get(url, headers=HEADERS) as resp:
                cached = resp.headers.get("X-Cache", "").startswith("HIT")
                if resp.status == 200:
                    data = bytearray()
                    async for chunk in resp.content.iter_chunked(64 * 1024):
                        data += chunk
                        if len(data) > MAX_IMAGE:
                            raise MangaError("Gambar halaman terlalu besar.")
                    body = bytes(data)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            log.info("Image download failed: %r", exc)
        if "mangadex.org" not in url:
            # MangaDex asks clients to report how its volunteer image servers behave.
            task = asyncio.create_task(self._report({
                "url": url, "success": bool(body), "cached": cached, "bytes": len(body),
                "duration": int((time.monotonic() - started) * 1000)}))
            self._reports.add(task)
            task.add_done_callback(self._reports.discard)
        if not body:
            raise MangaError("Gambar halaman gagal dimuat.")
        return body

    async def _report(self, payload: dict) -> None:
        try:
            async with self.session.post("https://api.mangadex.network/report", json=payload, headers=HEADERS):
                pass
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError):
            pass    # best effort only
