"""Offline reader checks for source selection, partial chapter lists and API refusals."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from stellar.cogs.manga import MangaCog
from stellar.manga.images import placeholder
from stellar.manga.komiku import parse_pages
from stellar.manga.mangadex import MangaError
from stellar.manga.mangapill import parse_pages as pill_pages, parse_search
from stellar.manga.store import MangaStore, Progress
from stellar.manga.ui import PickView, TitleView
from stellar.manga.web import Unavailable


def metadata(kind, path, **fields):
    data = {"@type": kind, "url": "https://komiku.to/" + path, **fields}
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def series(age=0, genre="Comedy"):
    return metadata("ComicSeries", "manga/test", name="Test", genre=[genre]) + f"age_rating:{age}," + (
        'gated:false,<a href="/tipe/manga"><a href="/test-chapter-1" data-track="read_first">'
        'chapters:[{slug:"chapter-99",is_premium:false},{slug:"chapter-100",is_premium:true}],chapterTotal:100')


def issue(number):
    return metadata("ComicIssue", f"test-chapter-{number}") + (
        'gated:false,pages:{chapter_id:42,is_premium:false,'
        f'<link rel="next" href="https://komiku.to/test-chapter-{number + 1}"/>'
        '<link rel="prev" href="https://komiku.to/wrong-chapter-5"/>'
        '<img src="https://image.komiku.to/test/1.jpg" alt="Test gambar 1">'
        '<img src="https://image.komiku.to/test/2.jpg" alt="Test gambar 2">')


INDEX = "<loc>https://komiku.to/manga/test</loc>"
SEARCH = ('<a href="/manga/42/test"><img/></a><a href="/manga/42/test"><div>Test</div></a>'
          '<div class="bg-purple-500">manga</div><div class="bg-card">Comedy</div>')
SERIES = ('<link rel="canonical" href="https://mangapill.com/manga/42/test"><h1>Test</h1>'
          '<label>Type</label><div>manga</div><a href="/search?genre=Comedy">Comedy</a>'
          '<a href="/chapters/42-2/test-chapter-1.5">Chapter 1.5</a>'
          '<a href="/chapters/42-1/test-chapter-1">Chapter 1</a>'
          '<a href="/chapters/77-3/another-chapter-2">Chapter 2</a>')
PAGES = ('<link rel="canonical" href="https://mangapill.com/chapters/42-1/test-chapter-1">'
         '<img class="js-page" data-src="https://cdn.readdetectiveconan.com/file/mangap/42/1.jpeg?t=123">'
         '<img class="js-page" data-src="https://cdn.readdetectiveconan.com/file/mangap/42/2.jpeg">')


class SourceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        store = MangaStore(":memory:")
        self.addCleanup(store.close)
        with patch("stellar.cogs.manga.MangaStore", return_value=store):
            self.cog = MangaCog(SimpleNamespace(session=Mock()))
        self.komiku = self.cog.web["komiku"]
        self.komiku._image = AsyncMock(return_value=placeholder("Test"))
        self.pill = self.cog.web["mangapill"]
        self.pill._image = AsyncMock(return_value=placeholder("Test"))

    async def test_source_menu_and_mangadex_outage(self):
        self.cog.api.search = AsyncMock(side_effect=MangaError("MangaDex sedang sibuk."))
        view = await self.cog._mangadex_result(1, "Test", None)
        menu, = [item for item in view.walk_children() if isinstance(item, discord.ui.Select)]
        self.assertEqual({opt.value for opt in menu.options}, {
            "mangadex:id", "mangadex:en", "mangapill:en", "mangabuddy:en", "shinigami:id", "komiku:id",
            "mangafire:en", "weebcentral:en"})

    async def test_komiku_first_next_resume(self):
        self.komiku._get = AsyncMock(side_effect=[INDEX, series(), issue(1), issue(2), issue(2)])
        results = await self.cog._web_result("komiku", 1, "Test")
        title = await results.on_pick(0)
        self.assertEqual([c.number for c in title.current], ["1", "99"])
        reader = await title._read(None, 0, 0)
        self.addCleanup(reader.close)
        self.assertIn("attachment://p1_1.jpg", str(reader.to_components()))
        self.assertEqual([c.number for c in reader.chapters], ["1", "2", "99"])
        await reader._chapter(None, 1)
        self.assertEqual(reader.chapters[reader.index].number, "2")
        self.assertEqual([c.number for c in title.current], ["1", "99"])
        ctx = SimpleNamespace(channel=None, author=SimpleNamespace(id=1), send=AsyncMock())
        await self.cog.manga_continue.callback(self.cog, ctx)
        resumed = await ctx.send.await_args.kwargs["view"].on_pick(0)
        self.addCleanup(resumed.close)
        self.assertEqual(resumed.chapters[resumed.index].number, "2")

    async def test_komiku_filters_and_page_origin(self):
        self.komiku._get = AsyncMock(side_effect=[INDEX, series(18), series(18)])
        self.assertEqual(await self.komiku.search("Test"), [])
        hit, = await self.komiku.search("Test", adult=True)
        self.assertTrue(hit.adult_only)
        self.assertEqual(await self.komiku.search("Test"), [])
        self.assertEqual(await self.komiku.search("Missing"), [])
        self.komiku._get = AsyncMock(return_value=series(genre="Shota"))
        self.komiku._titles.clear()
        self.assertEqual(await self.komiku.search("Test", adult=True), [])
        for bad in (issue(1).replace("image.komiku.to", "localhost"),
                    issue(1).replace("is_premium:false", "is_premium:true"), issue(2)):
            with self.assertRaises(MangaError):
                parse_pages("test-chapter-1", bad)

    async def test_mangapill_chapters_and_pages(self):
        self.pill._get = AsyncMock(side_effect=[SEARCH, SERIES, PAGES])
        results = await self.cog._web_result("mangapill", 1, "Test")
        title = await results.on_pick(0)
        self.assertIsInstance(title, TitleView)
        self.assertEqual(title.lang, "en")
        self.assertEqual([c.number for c in title.current], ["1", "1.5"])
        reader = await title._read(None, 0, 0)
        self.addCleanup(reader.close)
        self.assertEqual(len(reader.files()), 1)
        self.assertEqual(len(reader.pages.files), 2)
        self.assertTrue(reader.pages.files[0].endswith("1.jpeg?t=123"))
        await reader._ahead(None)
        saved, = await self.cog.store.history(1)
        self.assertEqual((saved.manga_id, saved.page), ("mangapill:42/test", 1))

    async def test_mangapill_filters_and_origins(self):
        self.assertEqual(parse_search("No results found", None, False), [])
        self.assertEqual(parse_search(SEARCH, "manhua", False), [])
        self.assertEqual(parse_search(SEARCH.replace("Comedy", "Ecchi"), None, False), [])
        self.assertEqual(parse_search(SEARCH.replace("Comedy", "Shota"), None, True), [])
        self.pill._get = AsyncMock(return_value=SERIES.replace("Comedy", "Mature"))
        self.assertTrue((await self.pill.manga("mangapill:42/test", adult=True)).adult_only)
        with self.assertRaises(MangaError):
            await self.pill.manga("mangapill:42/test")
        for html in [PAGES.replace("cdn.readdetectiveconan.com", "localhost"), PAGES.replace("42-1", "42-2")]:
            with self.assertRaises(MangaError):
                pill_pages("42-1/test-chapter-1", html)

    async def test_legacy_history_looks_up_title(self):
        self.cog.store.history = AsyncMock(return_value=[Progress("comick:test", "Test", "en", "old", "1", 3)])
        self.pill._get = AsyncMock(return_value=SEARCH)
        ctx = SimpleNamespace(channel=None, author=SimpleNamespace(id=1), send=AsyncMock())
        await self.cog.manga_continue.callback(self.cog, ctx)
        results = await ctx.send.await_args.kwargs["view"].on_pick(0)
        self.assertIsInstance(results, PickView)
        self.assertIn("Hasil MangaPill", str(results.to_components()))

    async def test_fallback_respects_source_language(self):
        self.pill._get = AsyncMock(side_effect=[SEARCH, Unavailable("403")])
        self.cog.web["mangabuddy"].search = AsyncMock(return_value=[])
        english = await self.cog._web_result("mangapill", 1, "Test")
        await english.on_pick(0)
        self.cog.web["mangabuddy"].search.assert_awaited_once_with("Test", None, adult=False)
        self.komiku._get = AsyncMock(side_effect=[INDEX, series()])
        self.cog.web["shinigami"].search = AsyncMock(side_effect=Unavailable("429"))
        retry = await self.cog._web_result("shinigami", 1, "Test")
        self.assertIn("Hasil Komiku", str(retry.to_components()))
