"""MangaFire renders its catalog and reader in JavaScript. Use the visible English controls."""
from __future__ import annotations

import asyncio
import os
import re
import time
from contextlib import asynccontextmanager
from urllib.parse import urlencode, urlsplit

from .mangadex import KINDS, Chapter, MangaError, one_per_number
from .web import CACHE_TTL, PAUSE, Unavailable, WebChapter, WebManga, WebSource, is_allowed

SITE = "https://mangafire.to"
SLUG = re.compile(r"[a-z0-9]+-[a-z0-9-]{1,240}")
CHAPTER = re.compile(r"([a-z0-9-]{1,260})/chapter/([a-z0-9]{1,32})")
CDN = re.compile(r"https://[a-z0-9-]+\.mfcdn\d*\.xyz/mf/[a-zA-Z0-9/_.-]+")
STATUS = {"Finished": "Tamat", "Releasing": "Berjalan", "On Hiatus": "Hiatus"}
RATINGS = {"Safe": "safe", "Suggestive": "suggestive", "Erotica": "erotica", "Pornographic": "pornographic"}


def parse_title(key: str, data: dict):
    badges, tags = data["badges"], data["tags"]
    rating = next((RATINGS[x] for x in badges if x in RATINGS), None)
    if not rating or not tags or not data["name"]:
        raise MangaError("Detail judul MangaFire tidak lengkap.")
    names = {tag.strip().casefold() for tag in tags}
    kind = next((x.lower() for x in badges if x.lower() in KINDS), "komik")
    manga = WebManga(id=MangaFire.PREFIX + key, title=data["name"], kind=kind, tags=tags,
                     status=next((STATUS[x] for x in badges if x in STATUS), ""),
                     year=next((int(x) for x in badges if re.fullmatch(r"[0-9]{4}", x)), None),
                     description=data["summary"], author=data["author"],
                     cover=data["cover"] if data["cover"].startswith("https://s.mfcdn.nl/images/poster/") else "",
                     long_strip=kind in ("manhwa", "manhua") or "long strip" in names,
                     source_name=MangaFire.NAME, link=f"{SITE}/title/{key}")
    return manga, rating, names


def parse_chapters(key: str, rows: list[dict]) -> list[Chapter]:
    chapters = {}
    for row in rows:
        path = row["path"].removeprefix("/title/")
        match = CHAPTER.fullmatch(path)
        number = re.fullmatch(r"Ch\.\s*(\d+(?:\.\d+)?)", row["label"])
        if not match or match[1] != key or not number or not row["english"]:
            continue
        chapters[path] = WebChapter(id=path, number=number[1], title=row["title"], group="", readable_at="",
                                    volume=row["volume"].removeprefix("Vol "), link=f"{SITE}/title/{path}")
    return one_per_number(sorted(chapters.values(), key=lambda c: float(c.number)))


class MangaFire(WebSource):
    PREFIX = "mangafire:"
    NAME = "MangaFire"
    LANG = "en"
    REFERER = SITE + "/"
    ID = SLUG

    @asynccontextmanager
    async def _browser(self):
        try:
            from playwright.async_api import Error, async_playwright
        except ImportError as exc:
            raise Unavailable("Playwright untuk MangaFire belum terpasang.") from exc
        async with self._gate:
            if time.monotonic() < self._paused_until:
                raise Unavailable("MangaFire sedang membatasi akses bot.")
            try:
                async with asyncio.timeout(90), async_playwright() as pw:
                    endpoint = os.getenv("MANGAFIRE_BROWSER_WS")
                    if endpoint:
                        browser = await pw.chromium.connect(endpoint, timeout=10000)
                    else:
                        browser = await pw.chromium.launch(channel=os.getenv("MANGAFIRE_CHANNEL") or None,
                                                           chromium_sandbox=True, timeout=15000)
                    try:
                        page = await browser.new_page(accept_downloads=False, service_workers="block", locale="en-US")
                        page.set_default_timeout(12000)
                        await page.route("**/*", self._route)
                        yield page
                    finally:
                        await browser.close()
            except (Error, TimeoutError) as exc:
                raise Unavailable("Browser MangaFire tidak bisa memuat halaman. Coba lagi nanti.") from exc

    async def _route(self, route):
        # Keep the browser on the source site. Discord images are fetched separately with a size limit.
        url = urlsplit(route.request.url)
        if route.request.resource_type == "image" and CDN.fullmatch(route.request.url):
            # Keep lazy image elements mounted while collecting their URLs, without downloading
            # every page into Chromium and then downloading it again for the Discord reader.
            await route.fulfill(content_type="image/svg+xml",
                                body='<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>')
        elif (url.scheme == "https" and url.netloc in {"mangafire.to", "s.mfcdn.nl"}
                and route.request.resource_type not in ("image", "media", "font")):
            await route.continue_()
        else:
            await route.abort()

    async def _visit(self, page, path: str):
        await asyncio.sleep(0.5)
        response = await page.goto(SITE + path, wait_until="domcontentloaded", timeout=20000)
        if response and response.status in (403, 429):
            self._paused_until = time.monotonic() + PAUSE
        if not response or not response.ok:
            raise Unavailable("Halaman MangaFire tidak tersedia.")

    async def _details(self, page, key: str):
        await self._visit(page, "/title/" + key)
        await page.locator("h1.hero__title").wait_for()
        await page.locator(".chip-group__chips a").first.wait_for(state="attached")
        more = page.locator(".chip--more")
        if await more.count():
            await more.first.click()
        data = await page.evaluate("""() => {
            const text = s => document.querySelector(s)?.textContent.trim() || '';
            const list = s => Array.from(document.querySelectorAll(s), e => e.textContent.trim());
            return {name: text('h1.hero__title'), badges: list('.hero__badges > .badge'),
                    tags: list('.chip-group__chips a.chip'), summary: text('.synopsis__text'),
                    author: text('.hero__credits a'), cover: document.querySelector('img.hero__img')?.src || ''};
        }""")
        return parse_title(key, data)

    async def search(self, title: str, kind: str | None = None, *, adult: bool = False) -> list[WebManga]:
        async with self._browser() as page:
            await self._visit(page, "/browse?" + urlencode({"keyword": title[:200], "sort": "relevance:desc"}))
            await page.locator("a.manga-row, .empty-state").first.wait_for(state="attached")
            hits = await page.locator("a.manga-row").evaluate_all("""els => els.map(e => [
                e.getAttribute('href'), e.querySelector('.manga-row__meta')?.textContent.split('·')[0].trim()
            ])""")
            result = []
            # The catalog rows lack ratings. Check each candidate before displaying it.
            for path, media in hits[:6]:
                key = path.removeprefix("/title/")
                if not SLUG.fullmatch(key) or (kind and (media or "").lower() != kind):
                    continue
                loaded, manga = self._titles.get(key, (0, None))
                if not manga or time.monotonic() - loaded >= CACHE_TTL:
                    try:
                        manga, rating, names = await self._details(page, key)
                    except Unavailable:
                        raise
                    except MangaError:
                        continue
                    if not is_allowed(rating, names, adult):
                        continue
                    manga.adult_only = not is_allowed(rating, names, False)
                    self._keep(self._titles, key, (time.monotonic(), manga))
                if (adult or not manga.adult_only) and (not kind or manga.kind == kind):
                    result.append(manga)
                if len(result) == 4:
                    break
            return result

    async def _load_manga(self, key: str):
        async with self._browser() as page:
            return await self._details(page, key)

    async def _english_chapters(self, key: str, number: str = "") -> list[Chapter]:
        async with self._browser() as page:
            await self._visit(page, "/title/" + key)
            await page.locator("a.chapter__num").first.wait_for(state="attached")
            await page.get_by_text("All languages", exact=True).first.click()
            await page.locator("button.dropdown__option").first.wait_for()
            english = page.get_by_role("option", name="English", exact=True)
            if not await english.count():
                return []
            await english.first.click()
            await page.wait_for_function("""() => {
                const flags = [...document.querySelectorAll('a.chapter__num img.flag')];
                return flags.length && flags.every(f => f.src.endsWith('/gb.png'));
            }""")
            links = page.locator("a.chapter__num")

            async def read_rows():
                return await links.evaluate_all("""els => els.map(e => {
                    const text = s => e.querySelector(s)?.textContent.trim() || '';
                    return {path: e.getAttribute('href'), english: e.querySelector('img.flag')?.src.endsWith('/gb.png'),
                            label: text('.chapter__label'), title: text('.chapter__name'), volume: text('.chapter__vol')};
                })""")

            if number:
                await page.get_by_placeholder("Chapter no.").fill(number.split(".")[0])
                await page.wait_for_function("""num => {
                    const labels = [...document.querySelectorAll('.chapter__label')];
                    return (labels.length && labels.every(el => el.textContent.trim().split(' ')[1]?.split('.')[0] === num))
                        || document.querySelector('.chapters__panel .empty-state');
                }""", arg=number.split(".")[0])
                return parse_chapters(key, await read_rows())

            # Fetch the first and last groups only. Some series have hundreds of listing pages.
            rows = await read_rows()
            last = page.locator('button[aria-label="Last page"]').first
            if rows and await last.count() and await last.is_enabled():
                await asyncio.sleep(0.6)
                await last.click()
                await page.wait_for_function("""old => {
                    const link = document.querySelector('a.chapter__num');
                    return link && link.getAttribute('href') !== old;
                }""", arg=rows[0]["path"])
                rows.extend(await read_rows())
            return parse_chapters(key, rows)

    async def _load_chapters(self, key: str) -> list[Chapter]:
        return await self._english_chapters(key)

    async def find(self, manga_id: str, number: str, chapters: list[Chapter]) -> tuple[list[Chapter], int]:
        if not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,4})?", number):
            raise MangaError("Masukkan nomor chapter, misalnya 12 atau 12.5.")
        if not any(c.number == number for c in chapters):
            try:
                matches = await self._english_chapters(self._key(manga_id), number)
            except Unavailable as exc:
                raise MangaError(f"Chapter {number} belum bisa dimuat dari MangaFire.") from exc
            chapters = one_per_number(sorted([*chapters, *matches], key=lambda c: float(c.number)))
        for i, chapter in enumerate(chapters):
            if chapter.number == number:
                return chapters, i
        raise MangaError(f"Chapter {number} tidak ditemukan di MangaFire.")

    async def _load_pages(self, chapter_id: str) -> list[str]:
        if not CHAPTER.fullmatch(chapter_id):
            raise MangaError("Chapter MangaFire tidak valid.")
        async with self._browser() as page:
            await self._visit(page, "/title/" + chapter_id)
            controls = page.locator("button.reader-progress__segment")
            await controls.first.wait_for(state="attached")
            total = await controls.count()
            if not 1 <= total <= 500:
                raise MangaError("Jumlah halaman MangaFire tidak didukung.")
            urls = {}
            # The reader mounts only a few pages at a time. Follow its page controls in order.
            for n in range(1, total + 1):
                if n in urls:
                    continue
                if n > 1:
                    await controls.nth(n - 1).click()
                await page.locator(f'img.reader-page__image[alt="Page {n}"]').wait_for(state="attached")
                visible = await page.locator("img.reader-page__image").evaluate_all("es => es.map(e=>[e.alt,e.src])")
                for label, url in visible:
                    if label.startswith("Page ") and label[5:].isdigit() and CDN.fullmatch(url):
                        urls[int(label[5:])] = url
                if n not in urls:
                    raise MangaError("Gambar halaman MangaFire tidak tersedia.")
            return [urls[n] for n in range(1, total + 1)]
