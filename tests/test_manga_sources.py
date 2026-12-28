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
from stellar.manga.store import MangaStore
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
COMIC = {"slug": "test", "title": "Test", "hid": "abc", "country": "jp", "media_type": "manga",
         "content_rating": "safe", "md_comic_md_genres": [{"md_genres": {"name": "Comedy"}}]}


class SourceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        store = MangaStore(":memory:")
        self.addCleanup(store.close)
        with patch("stellar.cogs.manga.MangaStore", return_value=store):
            self.cog = MangaCog(SimpleNamespace(session=Mock()))
        self.komiku = self.cog.web["komiku"]
        self.komiku._image = AsyncMock(return_value=placeholder("Test"))
        self.comick = self.cog.web["comick"]
        self.comick.catalog.request = AsyncMock(return_value=[COMIC])

    async def test_source_menu_and_mangadex_outage(self):
        self.cog.api.search = AsyncMock(side_effect=MangaError("MangaDex sedang sibuk."))
        view = await self.cog._mangadex_result(1, "Test", None)
        menu, = [item for item in view.walk_children() if isinstance(item, discord.ui.Select)]
        self.assertEqual({opt.value for opt in menu.options}, {
            "mangadex:id", "mangadex:en", "comick:id", "comick:en", "mangabuddy:en", "shinigami:id", "komiku:id"})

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

    async def test_comick_native_chapters_and_pages(self):
        async def get(url, params=None):
            if url.endswith("/comic/test"):
                return {"comic": COMIC}
            if url.endswith("/comic/abc/chapters"):
                lang = params["lang"]
                return {"chapters": [{"hid": lang, "lang": lang, "chap": "1"},
                                     {"hid": "paid", "lang": lang, "chap": "2", "is_premium": True}]}
            if url.endswith("/chapter/en"):
                return {"chapter": {"hid": "en", "md_images": [{"b2key": "one.jpg"}]}}
            self.fail(url)
        self.comick._get = get
        self.comick._image = AsyncMock(return_value=placeholder("Test"))
        results = await self.cog._web_result("comick", 1, "Test", lang="en")
        title = await results.on_pick(0)
        self.assertIsInstance(title, TitleView)
        self.assertEqual(title.lang, "en")
        self.assertEqual([c.id for c in title.current], ["en"])
        reader = await title._read(None, 0, 0)
        self.addCleanup(reader.close)
        self.assertEqual(len(reader.files()), 1)
        self.assertEqual(reader.pages.files, ["https://meo.comick.pictures/one.jpg"])

    async def test_comick_refused_and_shinigami_unavailable(self):
        self.comick._get = AsyncMock(side_effect=Unavailable("403"))
        self.komiku._get = AsyncMock(side_effect=[INDEX, series()])
        results = await self.cog._web_result("comick", 1, "Test", lang="id")
        alternative = await results.on_pick(0)
        self.assertIsInstance(alternative, PickView)
        self.assertIn("Hasil Komiku", str(alternative.to_components()))
        self.assertEqual((await alternative.on_pick(0)).manga.source, "Komiku")
        self.cog.web["mangabuddy"].search = AsyncMock(return_value=[])
        english = await self.cog._web_result("comick", 1, "Test", lang="en")
        self.assertIn("MangaBuddy", str((await english.on_pick(0)).to_components()))
        self.cog.web["shinigami"].search = AsyncMock(side_effect=Unavailable("429"))
        retry = await self.cog._web_result("shinigami", 1, "Test")
        self.assertIn("Hasil Komiku", str(retry.to_components()))
