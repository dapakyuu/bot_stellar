"""Exercise Discord views with a synthetic page and an in-memory reading history."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from stellar.cogs.manga import MangaCog
from stellar.http import ServiceError
from stellar.manga.images import placeholder
from stellar.manga.mangadex import MangaError
from stellar.manga.nhentai import NHentai
from stellar.manga.store import MangaStore
from stellar.manga.ui import PickView, ReaderView


def gallery():
    return {
        "id": 42, "media_id": "77", "title": {"pretty": "Test"},
        "tags": [{"name": "english", "id": 1}], "num_pages": 3,
        "pages": [{"number": n, "path": f"galleries/77/{n}.webp"} for n in range(1, 4)],
    }


class GalleryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        store = MangaStore(":memory:")
        self.addCleanup(store.close)
        with patch("stellar.cogs.manga.MangaStore", return_value=store):
            self.cog = MangaCog(SimpleNamespace(session=Mock()))
        self.api = self.cog.nhentai
        self.api.http.request = AsyncMock(return_value=gallery())
        self.api._image = AsyncMock(return_value=placeholder("Test"))
        channel = Mock(spec=discord.TextChannel)
        channel.is_nsfw.return_value = True
        self.ctx = SimpleNamespace(channel=channel, author=SimpleNamespace(id=123),
                                   bot_permissions=discord.Permissions.all(), defer=AsyncMock(),
                                   send=AsyncMock(return_value=SimpleNamespace(channel=channel, edit=AsyncMock())))

    def interaction(self, user_id=123):
        return SimpleNamespace(user=SimpleNamespace(id=user_id), channel=self.ctx.channel,
                               message=self.ctx.send.return_value, response=AsyncMock(),
                               edit_original_response=AsyncMock(), followup=AsyncMock())

    async def test_public_reader_and_resume(self):
        await self.cog.manga_code.callback(self.cog, self.ctx, 42)
        self.ctx.defer.assert_awaited_once_with()
        sent = self.ctx.send.await_args.kwargs
        self.assertFalse(sent.get("ephemeral"))
        view = sent["view"]
        self.addCleanup(view.close)
        self.assertIsInstance(view, ReaderView)
        self.assertEqual(sent["files"][0].filename, "p1_1.jpg")
        self.assertIn("attachment://p1_1.jpg", str(view.to_components()))
        self.assertNotIn("Daftar Chapter", str(view.to_components()))
        self.assertFalse(await view.interaction_check(self.interaction(999)))
        self.assertTrue(await view.interaction_check(self.interaction()))
        buttons = [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]
        self.assertTrue(buttons[0].disabled)
        click = self.interaction()
        await asyncio.gather(buttons[-1].callback(click), buttons[-1].callback(self.interaction()))
        click.edit_original_response.assert_awaited_once()
        self.assertEqual(view.start, (1, 0))
        progress, = await self.cog.store.history(123)
        self.assertTrue(progress.adult_only)
        self.assertEqual(progress.page, 1)
        self.assertEqual(await self.cog.store.history(999), [])
        await self.cog.manga_continue.callback(self.cog, self.ctx)
        resumed = await self.ctx.send.await_args.kwargs["view"].on_pick(0)
        self.addCleanup(resumed.close)
        self.assertEqual(resumed.start, (1, 0))
        await resumed._back(self.interaction())
        self.assertEqual(resumed.start, (0, 0))
        self.ctx.channel.is_nsfw.return_value = False
        self.assertFalse(await view.interaction_check(self.interaction()))
        await self.cog.manga_continue.callback(self.cog, self.ctx)
        self.assertNotIn("view", self.ctx.send.await_args.kwargs)
        await view.on_timeout()
        self.assertEqual(view.message.edit.await_args.kwargs["attachments"], [])

    async def test_search_and_link(self):
        results = {"result": [
            {"id": 12, "tag_ids": [19440]}, {"id": 13, "tag_ids": [32341]},
            {"id": 14, "tag_ids": [1], "blacklisted": True},
            {"id": 42, "english_title": "Test", "tag_ids": [1]},
        ]}
        self.api.http.request.side_effect = [results, gallery()]
        await self.cog._send_nhentai(self.ctx, "test")
        sent = self.ctx.send.await_args.kwargs
        self.assertFalse(sent.get("ephemeral"))
        menu = sent["view"]
        self.assertIsInstance(menu, PickView)
        self.assertTrue(menu.adult_only)
        self.assertEqual(len(menu.select.options), 1)
        reader = await menu.on_pick(0)
        self.addCleanup(reader.close)
        await self.cog._send_nhentai(self.ctx, "https://nhentai.net/g/42/")
        other = self.ctx.send.await_args.kwargs["view"]
        self.addCleanup(other.close)
        self.assertEqual(other.manga.id, reader.manga.id)
        self.assertEqual(self.api.http.request.await_count, 2)
        with self.assertRaises(MangaError):
            await self.cog.open_manga(reader.manga.id, adult=False)

    async def test_denied_before_network(self):
        self.ctx.channel.is_nsfw.return_value = False
        await self.cog._send_nhentai(self.ctx, "42")
        self.assertTrue(self.ctx.send.await_args.kwargs["ephemeral"])
        self.ctx.channel.is_nsfw.return_value = True
        self.ctx.bot_permissions.attach_files = False
        await self.cog._send_nhentai(self.ctx, "test")
        self.api.http.request.assert_not_awaited()

    async def test_image_rate_limit_pauses_requests(self):
        session = Mock()
        session.get.return_value = AsyncMock()
        session.get.return_value.__aenter__.return_value = SimpleNamespace(status=429, headers={"Retry-After": "30"})
        api = NHentai(session)
        api.http.request = AsyncMock(return_value=gallery())
        manga = await api.manga("nhentai:42", adult=True)
        pages = await api.pages(manga.id)
        for page in (0, 1):
            with self.assertRaisesRegex(MangaError, "membatasi"):
                await api.page(pages, page)
        session.get.assert_called_once()

    async def test_no_results_and_timeout(self):
        self.api.http.request.return_value = {"result": []}
        await self.cog._send_nhentai(self.ctx, "missing")
        self.assertIn("tidak ditemukan", self.ctx.send.await_args.args[0])
        self.api.http.request.return_value = gallery()
        await self.cog._send_nhentai(self.ctx, "42")
        view = self.ctx.send.await_args.kwargs["view"]
        self.assertEqual(view.timeout, 900)
        await view.on_timeout()
        self.assertTrue(all(item.disabled for item in view.walk_children() if isinstance(item, discord.ui.Button)))
        self.assertEqual(len(view.message.edit.await_args.kwargs["attachments"]), 1)

    async def test_reject_invalid_or_unavailable_gallery(self):
        wrong_path = gallery()
        wrong_path["pages"][0]["path"] = "https://example.org/file.jpg"
        for response in [None, wrong_path, {**gallery(), "tags": []},
                         {**gallery(), "tags": [{"id": 2, "name": "Shota"}]},
                         {**gallery(), "tags": [{"id": 19440, "name": "test"}]}]:
            self.api.http.request.return_value = response
            with self.assertRaises(MangaError):
                await self.cog._send_nhentai(self.ctx, "42")
        self.api.http.request.side_effect = ServiceError("API tidak tersedia")
        with self.assertRaisesRegex(MangaError, "API tidak tersedia"):
            await self.cog._send_nhentai(self.ctx, "42")
        self.api._image.assert_not_awaited()
        self.ctx.send.assert_not_awaited()
