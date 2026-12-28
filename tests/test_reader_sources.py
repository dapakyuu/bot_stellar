"""Public catalog parsing, filtering and navigation without external requests."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from stellar.cogs.manga import MangaCog
from stellar.manga.images import placeholder
from stellar.manga.mangadex import MangaError
from stellar.manga.mangafire import parse_chapters, parse_title
from stellar.manga.store import MangaStore
from stellar.manga.ui import TitleView, restore_chapters
from stellar.manga.web import Unavailable
from stellar.manga.weebcentral import parse_pages

KEY = "01J76XYB8HNWARAQ67A4GAWG5Y"
SEARCH = f'<a href="https://weebcentral.com/series/{KEY}/Test">Test</a>'
DETAIL = (SEARCH + '<h1>Test</h1><li><strong>Adult Content: </strong><a>No</a></li>'
          '<li><strong>Type: </strong><a>Manga</a></li>'
          '<a href="https://weebcentral.com/search?included_tag=Adventure">Adventure</a>')
CHAPTERS = ''.join(f'<a href="/chapters/{KEY[:-1]}{n}"><span class="">Page {n}</span></a>' for n in [2, 1])
PAGES = '<img src="https://hot.planeptune.us/manga/Test/0001-001.png" alt="Page 1">'
FIRE = dict(name="Test", badges=["Manga", "2015", "Safe"], tags=["Action"], cover="", summary="", author="")


def row(n):
    return dict(path=f"/title/ab-test/chapter/c{n}", label=f"Ch. {n}", english=True, title="", volume="")


class ReaderSources(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        store = MangaStore(":memory:")
        self.addCleanup(store.close)
        with patch("stellar.cogs.manga.MangaStore", return_value=store):
            self.cog = MangaCog(SimpleNamespace(session=Mock()))
        self.weeb = self.cog.web["weebcentral"]
        self.fire = self.cog.web["mangafire"]

    async def test_weebcentral_reader(self):
        self.weeb._get = AsyncMock(side_effect=[SEARCH, DETAIL, CHAPTERS, PAGES])
        self.weeb._image = AsyncMock(return_value=placeholder("Test"))
        view = await self.cog._web_result("weebcentral", 1, "Test")
        title = await view.on_pick(0)
        self.assertEqual([c.number for c in title.current], ["1", "2"])
        reader = await title._read(None, 0, 0)
        self.addCleanup(reader.close)
        self.assertEqual(len(reader.files()), 1)
        self.assertEqual((await self.cog.store.history(1))[0].manga_id, "weebcentral:" + KEY)
        for bad in [PAGES.replace("hot.planeptune.us", "localhost"), PAGES.replace("Page 1", "Page 2")]:
            with self.assertRaises(MangaError):
                parse_pages(bad)

    async def test_weebcentral_rating_and_cache(self):
        self.weeb._get = AsyncMock(side_effect=[SEARCH, DETAIL.replace(">No<", ">Yes<"), SEARCH])
        self.assertEqual(len(await self.weeb.search("Test", adult=True)), 1)
        self.assertEqual(await self.weeb.search("Test"), [])
        self.assertEqual(self.weeb._get.await_args.args[1]["adult"], "False")

    async def test_fire_number_search_resume_and_next(self):
        self.fire._load_manga = AsyncMock(return_value=parse_title("ab-test", FIRE))
        listing = parse_chapters("ab-test", [row(99), row(1), dict(row(3), english=False),
                                             dict(row(4), path="/title/ab-other/chapter/c4")])
        self.fire._load_chapters = AsyncMock(return_value=listing)
        self.fire._english_chapters = AsyncMock(side_effect=[
            parse_chapters("ab-test", [row(12)]), parse_chapters("ab-test", [row(13)])])
        self.fire._load_pages = AsyncMock(return_value=["https://o48.mfcdn2.xyz/mf/test/p.jpg"])
        self.fire._image = AsyncMock(return_value=placeholder("Test"))
        title = await TitleView.open(self.cog, 1, "mangafire:ab-test")
        self.assertIn("Cari chapter", str(title.to_components()))
        self.assertEqual([c.number for c in title.current], ["1", "99"])
        with self.assertRaises(MangaError):
            await title._find_chapter(None, "../1")
        reader = await title._find_chapter(None, "12")
        self.addCleanup(reader.close)
        await reader._chapter(None, 1)
        saved, = await self.cog.store.history(1)
        self.assertEqual(saved.number, "13")
        self.assertEqual([c.number for c in restore_chapters(listing, saved)], ["1", "13", "99"])

    async def test_fire_rating_and_fallback(self):
        with self.assertRaises(MangaError):
            parse_title("ab-test", dict(FIRE, badges=["Manga"]))
        self.fire._load_manga = AsyncMock(return_value=parse_title("ab-test", dict(FIRE, badges=["Erotica"])))
        self.assertTrue((await self.fire.manga("mangafire:ab-test", adult=True)).adult_only)
        with self.assertRaises(MangaError):
            await self.fire.manga("mangafire:ab-test")
        other = self.cog.web["mangapill"]
        other.search = AsyncMock(return_value=[])
        for source in ("mangafire", "weebcentral"):
            self.cog.web[source].search = AsyncMock(side_effect=Unavailable("timeout"))
            await self.cog._web_result(source, 1, "Test")
        self.assertEqual(other.search.await_count, 2)
