"""Manga screens. One message moves from search results to a title page to the reader."""
from __future__ import annotations

import asyncio
import io
import logging
import re
from typing import TYPE_CHECKING, Optional

import discord

from .. import theme
from ..checks import age_restricted
from . import images
from .komiku import Komiku, include_chapters
from .mangadex import ANY_LANG, LANGS, Chapter, Manga, MangaDex, MangaError, Pages, lang_name
from .mangafire import CHAPTER as FIRE_CHAPTER, MangaFire
from .nhentai import Gallery
from .store import MangaStore, Progress
from .web import Unavailable, WebChapter, WebSource

if TYPE_CHECKING:
    from ..cogs.manga import MangaCog

log = logging.getLogger("stellar.manga")
RETRY = "Coba lagi sebentar lagi."


def short(text: str, limit: int) -> str:
    text = discord.utils.escape_markdown(" ".join(text.split())).replace("[", "(").replace("]", ")")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def plain(text: str, limit: int) -> str:
    """For menus and buttons, which do not render markdown."""
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def find_chapter(chapters: list[Chapter], progress: Progress) -> Optional[int]:
    """Where the reader stopped; another group's version counts if theirs is gone."""
    for i, chapter in enumerate(chapters):
        if chapter.id == progress.chapter_id:
            return i
    return next((i for i, c in enumerate(chapters) if c.number and c.number == progress.number), None)


def restore_chapters(chapters: list[Chapter], progress: Progress) -> list[Chapter]:
    if progress.manga_id.startswith(Komiku.PREFIX):
        return include_chapters(progress.manga_id.removeprefix(Komiku.PREFIX), chapters, [progress.chapter_id])
    if progress.manga_id.startswith(MangaFire.PREFIX) and find_chapter(chapters, progress) is None:
        match = FIRE_CHAPTER.fullmatch(progress.chapter_id)
        if (match and match[1] == progress.manga_id.removeprefix(MangaFire.PREFIX)
                and re.fullmatch(r"\d+(?:\.\d+)?", progress.number)):
            saved = WebChapter(id=progress.chapter_id, number=progress.number, title="", volume="", group="",
                               readable_at="", link=f"https://mangafire.to/title/{progress.chapter_id}")
            return sorted([*chapters, saved], key=lambda c: float(c.number))
    return chapters


class Screen(theme.TimeoutLayout):
    """Base: only one click is handled at a time, and errors go to the user privately."""

    def __init__(self, cog: "MangaCog", owner_id: int, timeout: float = 300) -> None:
        super().__init__(timeout=timeout, owner_id=owner_id)
        self.cog = cog
        self.api: MangaDex | WebSource = cog.api
        self.store: MangaStore = cog.store
        self._busy = False
        self.adult_only = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await super().interaction_check(interaction):
            return False
        if self.adult_only and not age_restricted(interaction.channel):
            await interaction.response.send_message("Bacaan ini hanya tersedia di kanal 18+.", ephemeral=True)
            return False
        return True

    def files(self) -> list[discord.File]:
        return []

    def action(self, fn, *args):
        """Component callback: acknowledge, run `fn(interaction, *args)`, then show the screen it returns."""
        async def callback(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            if self._busy or self.is_finished():
                return
            self._busy = True
            try:
                screen: Screen = await fn(interaction, *args)
                if screen.adult_only and not age_restricted(interaction.channel):
                    screen.close()
                    raise MangaError("Bacaan ini hanya tersedia di kanal 18+.")
                screen.message = interaction.message
                await interaction.edit_original_response(view=screen, attachments=screen.files())
                if screen is not self:
                    self.close()
            except MangaError as exc:
                await interaction.followup.send(embed=theme.error(str(exc), RETRY), ephemeral=True)
            except Exception:
                log.exception("Manga screen action failed")
                await interaction.followup.send(embed=theme.error("Tampilan gagal diperbarui.", RETRY), ephemeral=True)
            finally:
                self._busy = False
        return callback

    def close(self) -> None:
        self.stop()

    async def on_timeout(self) -> None:
        theme.disable_all(self)
        try:
            if self.message:
                if self.adult_only and not age_restricted(self.message.channel):
                    await self.message.edit(view=theme.card("Bacaan ini hanya tersedia di kanal 18+."), attachments=[])
                    return
                await self.message.edit(view=self, attachments=self.files())
        except discord.HTTPException:
            pass


class PickView(Screen):
    """A list of titles with a menu: search results, history or followed titles."""

    def __init__(self, cog: "MangaCog", owner_id: int, heading: str, rows: list[tuple[str, str, str]],
                 on_pick, footer: str, *, adult_only: bool = False) -> None:
        """rows: (line shown in the message, menu label, menu description)"""
        super().__init__(cog, owner_id)
        self.adult_only = adult_only
        self.on_pick = on_pick
        self.select = discord.ui.Select(placeholder="Pilih judul…", options=[
            discord.SelectOption(label=plain(label, 100), description=plain(desc, 100) or None, value=str(i))
            for i, (_, label, desc) in enumerate(rows)])
        self.select.callback = self.action(self._pick)
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(heading), discord.ui.Separator(),
            discord.ui.TextDisplay("\n".join(line for line, _, _ in rows)), discord.ui.ActionRow(self.select),
            discord.ui.TextDisplay(f"-# {footer}"), accent_colour=theme.BRAND))

    async def _pick(self, interaction: discord.Interaction) -> Screen:
        return await self.on_pick(int(self.select.values[0]))


class ChapterNumber(discord.ui.Modal, title="Cari chapter MangaFire"):
    number = discord.ui.TextInput(label="Nomor chapter", placeholder="Misalnya 12 atau 12.5", max_length=11)

    def __init__(self, view: "TitleView"):
        super().__init__(timeout=180)
        self.view = view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if await self.view.interaction_check(interaction):
            await self.view.action(self.view._find_chapter, self.number.value.strip())(interaction)


class TitleView(Screen):
    """One title: cover, summary, chapter menu, follow button."""

    PER_PAGE = 25

    def __init__(self, cog: "MangaCog", owner_id: int, manga: Manga) -> None:
        super().__init__(cog, owner_id)
        self.api = cog.api_for(manga.id)
        self.manga = manga
        self.adult_only = manga.adult_only
        self.cover: Optional[bytes] = None
        self.chapters: dict[str, list[Chapter]] = {}
        self.progress: Optional[Progress] = None
        self.following = False
        self.refused = False        # the source would not give its chapter list
        self.lang = "en"
        self.page = 0

    @classmethod
    async def open(cls, cog: "MangaCog", owner_id: int, manga_id: str, lang: str | None = None,
                   *, adult: bool = False) -> "TitleView":
        view = cls(cog, owner_id, await cog.open_manga(manga_id, adult=adult))
        view.cover, *found = await asyncio.gather(
            view.api.cover(view.manga), *(view._load_chapters(lang) for lang in LANGS))
        view.chapters = dict(zip(LANGS, found))
        view.progress = next((p for p in await view.store.history(owner_id) if p.manga_id == manga_id), None)
        if view.progress and view.progress.lang in view.chapters:
            saved = view.progress.lang
            view.chapters[saved] = restore_chapters(view.chapters[saved], view.progress)
        view.following = any(f.manga_id == manga_id for f in await view.store.follows(owner_id))
        if lang and view.chapters.get(lang):
            view.lang = lang
        elif view.progress and view.chapters.get(view.progress.lang):
            view.lang = view.progress.lang
        else:
            view.lang = next((lang for lang, chapters in view.chapters.items() if chapters), "en")
        view._show_position()
        view.build()
        return view

    async def _load_chapters(self, lang: str) -> list[Chapter]:
        try:
            return await self.api.chapters(self.manga.id, lang)
        except MangaError:
            if self.manga.source == "MangaDex":
                raise
            self.refused = True     # keep the page and its link to the site
            return []

    def _show_position(self) -> None:
        self.page = (self.resume_at or 0) // self.PER_PAGE

    @property
    def current(self) -> list[Chapter]:
        return self.chapters.get(self.lang) or []

    @property
    def resume_at(self) -> Optional[int]:
        return find_chapter(self.current, self.progress) if self.progress else None

    def files(self) -> list[discord.File]:
        return [discord.File(io.BytesIO(self.cover), "cover.jpg")] if self.cover else []

    def build(self) -> None:
        self.clear_items()
        manga, chapters = self.manga, self.current
        facts = " · ".join(filter(None, [manga.badge, manga.status, str(manga.year or ""), short(manga.author, 80)]))
        text = f"### {short(manga.title, 150)}\n-# {facts}"
        if manga.description:
            text += f"\n{short(manga.description, 350)}"
        if manga.tags:
            text += f"\n-# {', '.join(manga.tags[:8])}"
        box = discord.ui.Container(accent_colour=theme.BRAND)
        box.add_item(discord.ui.Section(text, accessory=discord.ui.Thumbnail("attachment://cover.jpg"))
                     if self.cover else discord.ui.TextDisplay(text))
        box.add_item(discord.ui.Separator())
        if chapters:
            self._add_reading(box, chapters)
        else:
            hint = "Baca lewat tautan resmi atau cari di sumber lain." if manga.official else "Cari di sumber lain."
            problem = f"Belum ada chapter Indonesia atau Inggris yang bisa dibaca di {manga.source}."
            if self.refused:
                problem = f"{manga.source} sedang tidak memberi daftar chapter ke bot."
                hint = f"Tekan **Baca di {manga.source}** untuk membukanya di browser, atau cari di sumber lain."
            box.add_item(discord.ui.TextDisplay(f"⚠️ {problem}\n-# 💡 {hint}"))
        kind = manga.kind if manga.kind in ("manga", "manhwa", "manhua") else None
        box.add_item(self.cog.source_menu(manga.title, kind))
        follow = discord.ui.Button(label="Berhenti Ikuti" if self.following else "Ikuti",
                                   emoji="🔕" if self.following else "🔔")
        follow.callback = self.action(self._toggle_follow)
        # New chapters are only watched on MangaDex.
        row = discord.ui.ActionRow(*([follow] if manga.source == "MangaDex" else []))
        site = manga.source if manga.source == "MangaDex" else f"Baca di {manga.source}"
        for label, url in [*manga.official, (site, manga.url)]:
            row.add_item(discord.ui.Button(label=label, url=url))
        box.add_item(row)
        self.add_item(box)

    def _add_reading(self, box: discord.ui.Container, chapters: list[Chapter]) -> None:
        available = [lang for lang in LANGS if self.chapters.get(lang)]
        heading = "Chapter awal dan terbaru" if isinstance(self.api, MangaFire) else f"{len(chapters)} chapter"
        box.add_item(discord.ui.TextDisplay(f"**{heading}** · {LANGS[self.lang]}"))
        resume = self.resume_at
        start = discord.ui.Button(label=plain(f"Lanjut {chapters[resume].label}", 80) if resume is not None
                                  else "Mulai Baca", emoji="📖", style=discord.ButtonStyle.primary)
        start.callback = (self.action(self._read, resume, self.progress.page)
                          if resume is not None and self.progress else self.action(self._read, 0, 0))
        newest = discord.ui.Button(label=plain(f"Terbaru: {chapters[-1].label}", 80), emoji="🆕")
        newest.callback = self.action(self._read, len(chapters) - 1, 0)
        row = discord.ui.ActionRow(start, newest)
        if isinstance(self.api, MangaFire):
            lookup = discord.ui.Button(label="Cari chapter", emoji="🔎")
            lookup.callback = self._ask_chapter
            row.add_item(lookup)
        for lang in available if len(available) > 1 else []:
            if lang != self.lang:
                button = discord.ui.Button(label=f"Ganti ke {LANGS[lang].split()[1]}", emoji="🌐")
                button.callback = self.action(self._set_lang, lang)
                row.add_item(button)
        box.add_item(row)
        first = self.page * self.PER_PAGE
        self.select = discord.ui.Select(placeholder="Pilih chapter…", options=[
            discord.SelectOption(label=plain(" · ".join(filter(None, [c.label, c.title])), 100), value=str(i),
                                 description=plain(c.group, 100) or None, emoji="🔖" if i == resume else None)
            for i, c in enumerate(chapters[first:first + self.PER_PAGE], first)])
        self.select.callback = self.action(self._pick)
        box.add_item(discord.ui.ActionRow(self.select))
        pages = -(-len(chapters) // self.PER_PAGE)
        if pages > 1:
            buttons = []
            for emoji, target in (("⏮️", 0), ("◀️", self.page - 1), (None, self.page),
                                  ("▶️", self.page + 1), ("⏭️", pages - 1)):
                button = discord.ui.Button(emoji=emoji, label=None if emoji else f"Daftar {self.page + 1}/{pages}",
                                           disabled=target == self.page or not 0 <= target < pages)
                button.callback = self.action(self._turn, target)
                buttons.append(button)
            box.add_item(discord.ui.ActionRow(*buttons))

    async def _ask_chapter(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ChapterNumber(self))

    async def _find_chapter(self, _: discord.Interaction, number: str) -> Screen:
        assert isinstance(self.api, MangaFire)
        chapters, index = await self.api.find(self.manga.id, number, self.current)
        return await ReaderView.open(self.cog, self.owner_id or 0, self.manga, self.lang, chapters, index, 0)

    async def _turn(self, _: discord.Interaction, page: int) -> Screen:
        self.page = page
        self.build()
        return self

    async def _set_lang(self, _: discord.Interaction, lang: str) -> Screen:
        self.lang = lang
        self._show_position()
        self.build()
        return self

    async def _toggle_follow(self, interaction: discord.Interaction) -> Screen:
        if self.following:
            await self.store.unfollow(interaction.user.id, self.manga.id)
            text = "🔕 Kamu tidak lagi mengikuti judul ini."
        else:
            can = interaction.app_permissions
            in_thread = isinstance(interaction.channel, discord.Thread)
            if not (can.view_channel and (can.send_messages_in_threads if in_thread else can.send_messages)):
                raise MangaError("Stellar tidak punya izin mengirim pesan di channel ini, jadi tidak bisa memberi kabar.")
            lang = self.lang if self.current else ANY_LANG
            await self.store.follow(interaction.user.id, self.manga, lang, interaction.channel_id or 0)
            text = f"🔔 Chapter baru ({lang_name(lang)}) akan dikabarkan di channel ini."
        self.following = not self.following
        self.build()
        await interaction.followup.send(embed=theme.success(text), ephemeral=True)
        return self

    async def _pick(self, interaction: discord.Interaction) -> Screen:
        return await self._read(interaction, int(self.select.values[0]), 0)

    async def _read(self, _: discord.Interaction, index: int, page: int) -> Screen:
        return await ReaderView.open(self.cog, self.owner_id or 0, self.manga, self.lang, self.current, index, page)


class ReaderView(Screen):
    """Shows one manga page, or several strip pieces, at a time.

    A position is (page, piece): long strips are cut into pieces, so a screen
    may start and end in the middle of a page."""

    STRIP_PIECES = 6
    MAX_UPLOAD = 8 * 1024 * 1024

    def __init__(self, cog: "MangaCog", owner_id: int, manga: Manga, lang: str, chapters: list[Chapter]) -> None:
        super().__init__(cog, owner_id, timeout=900)
        self.api = cog.api_for(manga.id)
        self.manga = manga
        self.adult_only = manga.adult_only
        self.lang = lang
        self.chapters = chapters
        self.index = 0
        self.pages: Pages
        self.strip = manga.long_strip
        self.start = self.end = (0, 0)
        self.trail: list[tuple[int, int]] = []       # where earlier screens started
        self.shown: list[tuple[str, bytes]] = []
        self._cache: dict[int, asyncio.Task[list[bytes]]] = {}

    @classmethod
    async def open(cls, cog: "MangaCog", owner_id: int, manga: Manga, lang: str, chapters: list[Chapter],
                   index: int, page: int) -> "ReaderView":
        view = cls(cog, owner_id, manga, lang, chapters)
        try:
            await view._load(index, page)
        except MangaError:
            view.close()
            raise
        return view

    def close(self) -> None:
        super().close()
        self._forget()

    async def on_timeout(self) -> None:
        self._forget()
        await super().on_timeout()

    def _forget(self) -> None:
        for task in self._cache.values():
            task.cancel()
        self._cache = {}

    # ---------------------------------------------------------- loading
    async def _load(self, index: int, page: int) -> None:
        """Open a chapter. The old one stays on screen if this fails."""
        pages = await self.api.pages(self.chapters[index].id)
        page = min(page, len(pages.files) - 1)
        old = self.index, getattr(self, "pages", pages), self._cache, self.strip
        self.index, self.pages, self._cache = index, pages, {}
        try:
            self.strip = self.manga.long_strip or len(await self._pieces(page)) > 1
            await self._show((page, 0))
        except MangaError:
            self._forget()
            self.index, self.pages, self._cache, self.strip = old
            raise
        for task in old[2].values():
            task.cancel()
        if pages.neighbors:
            entries = {c.id: c for c in [*self.chapters, *pages.neighbors]}
            self.chapters = sorted(entries.values(), key=lambda c: float(c.number))
            self.index = self.chapters.index(entries[pages.chapter_id])
        self.trail = []
        self.build()

    async def _fetch(self, pages: Pages, page: int) -> list[bytes]:
        # `pages` is passed in: a preload must not switch chapters along with the reader.
        if pages.expired:
            await self.api.renew(pages)
        try:
            data = await self.api.page(pages, page)
        except Unavailable:
            raise  # the source is rate-limiting requests, including renewals
        except MangaError:      # that image server may be down: ask for another one
            await self.api.renew(pages)
            data = await self.api.page(pages, page)
        try:
            return await asyncio.to_thread(images.split, data)
        except Exception as exc:
            log.warning("Page %s of chapter %s is unreadable: %r", page, pages.chapter_id, exc)
            return [images.placeholder(f"Halaman {page + 1} rusak")]     # do not block the rest

    def _want(self, page: int) -> asyncio.Task[list[bytes]]:
        task = self._cache.get(page)
        if task is None or (task.done() and (task.cancelled() or task.exception())):
            task = self._cache[page] = asyncio.create_task(self._fetch(self.pages, page))
            # Read the result so a failed preload does not log "exception was never retrieved".
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return task

    async def _pieces(self, page: int) -> list[bytes]:
        return await self._want(page)

    async def _show(self, start: tuple[int, int]) -> None:
        """Fill the screen from `start`, then preload what comes next."""
        total, limit = len(self.pages.files), self.STRIP_PIECES if self.strip else 1
        page, piece = start
        for ahead in range(page, min(total, page + (3 if self.strip else 1))):
            self._want(ahead)
        shown: list[tuple[str, bytes]] = []
        size = 0
        while page < total and len(shown) < limit:
            try:
                pieces = await self._pieces(page)
            except MangaError:
                if shown:
                    break       # show what did load; the next click tries this page again
                raise
            if piece >= len(pieces):
                page, piece = page + 1, 0
                continue
            if shown and size + len(pieces[piece]) > self.MAX_UPLOAD:
                break
            shown.append((f"p{page + 1}_{piece + 1}.jpg", pieces[piece]))
            size += len(pieces[piece])
            piece += 1
            if piece >= len(pieces):
                page, piece = page + 1, 0
        self.shown, self.start, self.end = shown, start, (page, piece)
        for old in [p for p in self._cache if p < start[0] - 4 or p > page + 4]:
            self._cache.pop(old).cancel()
        for ahead in range(page, min(total, page + (4 if self.strip else 2))):
            self._want(ahead)
        try:
            await self.store.save(self.owner_id or 0, self.manga, self.lang, self.chapters[self.index], start[0])
        except Exception:
            log.exception("Could not save reading progress")   # reading goes on

    # ---------------------------------------------------------- layout
    def files(self) -> list[discord.File]:
        return [discord.File(io.BytesIO(data), name) for name, data in self.shown]

    def build(self) -> None:
        self.clear_items()
        chapter, total = self.chapters[self.index], len(self.pages.files)
        first = self.start[0] + 1
        last = min(total, self.end[0] + (1 if self.end[1] else 0))
        where = f"Hal. {first}/{total}" if last <= first else f"Hal. {first}-{last}/{total}"
        if isinstance(self.manga, Gallery):
            name = f"nHentai · 18+ · Kode `{self.manga.id.split(':')[1]}`"
        else:
            name = " · ".join(filter(None, [chapter.label, short(chapter.title, 80)]))
        box = discord.ui.Container(accent_colour=theme.BRAND)
        box.add_item(discord.ui.TextDisplay(f"### {short(self.manga.title, 100)}\n{name}"))
        for filename, _ in self.shown:      # one gallery each keeps strips stacked vertically
            box.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{filename}")))
        done, last_chapter = self.end[0] >= total, self.index >= len(self.chapters) - 1
        back = discord.ui.Button(emoji="◀️", disabled=self.start == (0, 0))
        spot = discord.ui.Button(label=where, disabled=True)
        ahead = discord.ui.Button(emoji="▶️", style=discord.ButtonStyle.primary, disabled=done and last_chapter,
                                  label="Chapter Berikutnya" if done and not last_chapter else None)
        back.callback, ahead.callback = self.action(self._back), self.action(self._ahead)
        box.add_item(discord.ui.ActionRow(back, spot, ahead))
        if isinstance(self.manga, Gallery):
            box.add_item(discord.ui.TextDisplay(
                f"-# [Buka di nHentai]({self.manga.url}) · Hanya peminta yang bisa membalik halaman."
                " Lanjutkan dengan `/manga continue`."))
            self.add_item(box)
            return
        previous = discord.ui.Button(label="Ch. Sebelumnya", emoji="⏮️", disabled=self.index == 0)
        following = discord.ui.Button(label="Ch. Berikutnya", emoji="⏭️", disabled=last_chapter)
        listing = discord.ui.Button(label="Daftar Chapter", emoji="📑")
        previous.callback, following.callback = self.action(self._chapter, -1), self.action(self._chapter, 1)
        listing.callback = self.action(self._title)
        box.add_item(discord.ui.ActionRow(previous, following, listing))
        box.add_item(discord.ui.TextDisplay(
            f"-# Terjemahan: {short(chapter.group, 80) or 'tanpa grup'} · [{self.manga.source}]({chapter.url})"
            " · lanjut nanti dengan `/manga continue`"))
        self.add_item(box)

    # ---------------------------------------------------------- buttons
    async def _ahead(self, interaction: discord.Interaction) -> Screen:
        if self.end[0] >= len(self.pages.files):
            return await self._chapter(interaction, 1)
        before = self.start
        await self._show(self.end)
        self.trail.append(before)
        self.build()
        return self

    async def _back(self, _: discord.Interaction) -> Screen:
        target = self.trail[-1] if self.trail else (max(0, self.start[0] - (3 if self.strip else 1)), 0)
        await self._show(target)
        self.trail = self.trail[:-1]
        self.build()
        return self

    async def _chapter(self, _: discord.Interaction, step: int) -> Screen:
        index = max(0, min(self.index + step, len(self.chapters) - 1))
        if isinstance(self.api, MangaFire):
            current = float(self.chapters[self.index].number)
            if abs(float(self.chapters[index].number) - current) > 1:
                number = int(current) + step if current.is_integer() or step > 0 else int(current)
                chapters, index = await self.api.find(self.manga.id, str(number), self.chapters)
                old = self.chapters
                self.chapters = chapters
                try:
                    await self._load(index, 0)
                except MangaError:
                    self.chapters = old
                    raise
                return self
        await self._load(index, 0)
        return self

    async def _title(self, interaction: discord.Interaction) -> Screen:
        return await TitleView.open(self.cog, self.owner_id or 0, self.manga.id,
                                    adult=age_restricted(interaction.channel))
