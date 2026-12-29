"""Baca manga, manhwa, dan manhua. Every command works as /name and st.name."""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import TYPE_CHECKING, Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import theme
from ..checks import age_restricted
from ..manga.komiku import Komiku
from ..manga.mangabuddy import MangaBuddy
from ..manga.mangadex import LANGS, Chapter, Manga, MangaDex, MangaError, lang_name
from ..manga.mangafire import MangaFire
from ..manga.mangapill import MangaPill
from ..manga.nhentai import NHentai
from ..manga.shinigami import Shinigami
from ..manga.store import Follow, MangaStore
from ..manga.ui import RETRY, PickView, ReaderView, Screen, TitleView, find_chapter, restore_chapters, short
from ..manga.web import Unavailable, WebSource
from ..manga.weebcentral import WeebCentral

if TYPE_CHECKING:
    from ..bot import Stellar

log = logging.getLogger("stellar.manga")
FALLBACKS = {"shinigami": "komiku", "mangapill": "mangabuddy", "weebcentral": "mangapill", "mangafire": "mangapill"}
# Left out of the menus while they refuse the server the bot runs on. Saved progress still opens them.
HIDDEN = {"shinigami", "mangafire"}
SearchSource = Literal["mangapill", "komiku", "mangabuddy", "weebcentral"]
UUID = r"[0-9a-f-]{36}"
GALLERY = re.compile(r"(?:https://(?:www\.)?nhentai\.net/g/)?([0-9]{1,12})/?", re.I)


def _same(a: Chapter, b: Chapter) -> bool:
    """The same chapter from another group. Some groups leave the volume empty."""
    return a.number == b.number and (a.volume == b.volume or not a.volume or not b.volume)


class ReadButton(discord.ui.DynamicItem[discord.ui.Button], template=rf"stellar:manga:(?P<id>{UUID})"):
    """"Baca" on new-chapter messages. Keeps working after a restart."""

    def __init__(self, manga_id: str) -> None:
        super().__init__(discord.ui.Button(label="Baca", emoji="📖", style=discord.ButtonStyle.primary,
                                           custom_id=f"stellar:manga:{manga_id}"))
        self.manga_id = manga_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item, match) -> "ReadButton":
        return cls(match["id"])

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("MangaCog")  # type: ignore[attr-defined]
        await interaction.response.defer(thinking=True)
        try:
            view = await TitleView.open(cog, interaction.user.id, self.manga_id)
        except Exception as exc:
            if not isinstance(exc, MangaError):
                log.exception("Could not open %s", self.manga_id)
            text = str(exc) if isinstance(exc, MangaError) else "Judul ini gagal dibuka."
            await interaction.followup.send(embed=theme.error(text, RETRY))
            return
        view.message = await interaction.followup.send(view=view, files=view.files(), wait=True)


class MangaCog(commands.Cog):
    def __init__(self, bot: "Stellar") -> None:
        self.bot = bot
        assert bot.session
        self.api = MangaDex(bot.session)
        self.web: dict[str, WebSource] = {
            "mangapill": MangaPill(bot.session), "komiku": Komiku(bot.session),
            "shinigami": Shinigami(bot.session), "mangabuddy": MangaBuddy(bot.session),
            "mangafire": MangaFire(bot.session), "weebcentral": WeebCentral(bot.session),
        }
        self.nhentai = NHentai(bot.session)
        self.web["nhentai"] = self.nhentai
        self.store = MangaStore()

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(ReadButton)
        self.check_chapters.start()

    async def cog_unload(self) -> None:
        self.check_chapters.cancel()
        self.store.close()

    def api_for(self, manga_id: str) -> MangaDex | WebSource:
        source, found, _ = manga_id.partition(":")      # MangaDex ids have no prefix
        if not found:
            return self.api
        if source not in self.web:
            raise MangaError("Sumber judul ini sudah tidak dipakai. Cari lagi judulnya di sumber lain.")
        return self.web[source]

    async def open_manga(self, manga_id: str, *, adult: bool = False) -> Manga:
        api = self.api_for(manga_id)
        if isinstance(api, WebSource):
            return await api.manga(manga_id, adult=adult)
        return await api.manga(manga_id)

    # ---------------------------------------------------------- commands
    async def _search(self, ctx: commands.Context, title: str, kind: Optional[str] = None) -> None:
        await ctx.defer()
        view = await self._mangadex_result(ctx.author.id, title, kind)
        view.message = await ctx.send(view=view)

    def _alternatives(self, user_id: int, title: str, kind: str | None, problem: str, *, adult: bool = False) -> Screen:
        view = Screen(self, user_id)
        view.adult_only = adult
        view.add_item(discord.ui.Container(
            discord.ui.TextDisplay(f"{problem}\nCoba cari di sumber lain."),
            self.source_menu(title, kind), accent_colour=theme.WARNING))
        return view

    async def _mangadex_result(self, user_id: int, title: str, kind: str | None, lang: str | None = None):
        try:
            found = await self.api.search(title, kind, lang)
        except MangaError as exc:
            return self._alternatives(user_id, title, kind, str(exc))
        if not found:
            return self._alternatives(user_id, title, kind, "Judul tidak ditemukan di MangaDex.")
        rows = []
        for n, manga in enumerate(found, 1):
            facts = " · ".join(filter(None, [manga.badge, manga.status, str(manga.year or "")]))
            lock = "" if manga.readable else " 🔒"
            rows.append((f"`{n:>2}` **{short(manga.title, 70)}**{lock}\n-# {facts}", f"{n}. {manga.title}", facts))

        async def pick(i: int) -> TitleView:
            return await TitleView.open(self, user_id, found[i].id, lang)
        language = lang_name(lang) if lang else "Indonesia/Inggris"
        view = PickView(self, user_id, f"### 📚 Hasil MangaDex untuk “{short(title, 80)}”", rows, pick,
                        f"🔒 = chapter {language} belum ditemukan di MangaDex")
        view.add_item(self.source_menu(title, kind))
        return view

    @commands.hybrid_group(name="manga", invoke_without_command=True, description="Baca manga, manhwa, dan manhua.")
    async def manga(self, ctx: commands.Context, *, judul: str) -> None:
        await self._search(ctx, judul)

    @manga.command(name="read", description="Cari dan baca manga, manhwa, atau manhua.")
    @app_commands.describe(judul="Judul yang dicari")
    async def manga_read(self, ctx: commands.Context, *, judul: str) -> None:
        await self._search(ctx, judul)

    def source_menu(self, title: str, kind: str | None = None) -> discord.ui.ActionRow:
        menu = discord.ui.Select(placeholder="Pilih sumber dan bahasa chapter", options=[
            discord.SelectOption(label=f"MangaDex · {label}", value=f"mangadex:{lang}")
            for lang, label in LANGS.items()
        ] + [discord.SelectOption(label=f"{api.NAME} · {LANGS[api.LANG]}", value=f"{source}:{api.LANG}")
             for source, api in self.web.items() if api.LANG in LANGS and source not in HIDDEN])

        async def lookup(interaction: discord.Interaction) -> None:
            source, lang = menu.values[0].split(":")
            await interaction.response.defer(ephemeral=True, thinking=True)
            if source == "mangadex":
                view = await self._mangadex_result(interaction.user.id, title, kind, lang)
            else:
                view = await self._web_result(source, interaction.user.id, title, kind,
                                              adult=age_restricted(interaction.channel))
            view.message = await interaction.followup.send(view=view, ephemeral=True, wait=True)

        menu.callback = lookup
        return discord.ui.ActionRow(menu)

    async def _web_result(self, source: str, user_id: int, title: str, kind: str | None = None, *,
                          adult: bool = False, notice: str = "") -> Screen:
        api = self.web[source]
        fallback = FALLBACKS.get(source)
        try:
            found = await api.search(title, kind, adult=adult)
        except MangaError as exc:
            if fallback and isinstance(exc, Unavailable):
                return await self._web_result(fallback, user_id, title, kind, adult=adult,
                                              notice=notice + f"{api.NAME} tidak dapat diakses.\n")
            return self._alternatives(user_id, title, kind, notice + str(exc), adult=adult)
        if not found:
            return self._alternatives(user_id, title, kind, notice + f"Judul tidak ditemukan di {api.NAME}.",
                                      adult=adult)
        found = sorted(found, key=lambda m: m.title.casefold() != title.strip().casefold())[:12]
        rows = []
        for n, manga in enumerate(found, 1):
            facts = " · ".join(filter(None, [manga.badge, manga.status]))
            # No link here: the tags are only known, and checked, when a title is opened.
            rows.append((f"`{n:>2}` **{short(manga.title, 70)}**\n-# {facts}", f"{n}. {manga.title}", facts))

        async def pick(i: int) -> Screen:
            selected = found[i]
            try:
                view = await TitleView.open(self, user_id, selected.id, api.LANG, adult=adult)
            except Unavailable:
                if not fallback:
                    raise
            else:
                if not fallback or view.current:
                    return view
                view.close()
            return await self._web_result(fallback, user_id, selected.title, kind, adult=adult,
                                          notice=f"Chapter {api.NAME} tidak tersedia. Berikut pencarian alternatif.\n")

        language = lang_name(api.LANG)
        view = PickView(self, user_id, f"{notice}### 📚 Hasil {api.NAME} untuk “{short(title, 80)}”", rows, pick,
                        f"Pilih judul untuk membaca di Discord · {language}", adult_only=adult)
        view.add_item(self.source_menu(title, kind))
        return view

    @manga.command(name="search", description="Cari dan baca komik dari sumber pilihan di Discord.")
    async def manga_search(self, ctx: commands.Context, sumber: SearchSource, *, judul: str) -> None:
        await ctx.defer(ephemeral=True)
        view = await self._web_result(sumber, ctx.author.id, judul, adult=age_restricted(ctx.channel))
        view.message = await ctx.send(view=view, ephemeral=True)

    @manga.command(name="nhentai", description="Cari dan baca galeri nHentai di chat. Seluruh kanal 18+ bisa melihatnya.")
    @app_commands.describe(kueri="Judul, kode galeri (mis. 706958), atau tautan nHentai")
    async def manga_nhentai(self, ctx: commands.Context, *, kueri: str) -> None:
        await self._send_nhentai(ctx, kueri)

    @manga.command(name="kode", description="Baca galeri nHentai lewat kode angka. Seluruh kanal 18+ bisa melihatnya.")
    async def manga_code(self, ctx: commands.Context, kode: commands.Range[int, 1, 999999999999]) -> None:
        await self._send_nhentai(ctx, str(kode))

    async def _send_nhentai(self, ctx: commands.Context, query: str) -> None:
        if not age_restricted(ctx.channel):
            await ctx.send("Gunakan perintah ini di kanal teks 18+.", ephemeral=True)
            return

        query = query.strip()
        if not query or len(query) > 200:
            await ctx.send("Masukkan judul, kode galeri, atau tautan hingga 200 karakter.", ephemeral=True)
            return
        match = GALLERY.fullmatch(query)
        if match and not int(match[1]):
            await ctx.send("Kode galeri harus lebih besar dari nol.", ephemeral=True)
            return
        if not ctx.bot_permissions.attach_files:
            await ctx.send("Stellar perlu izin **Attach Files** untuk menampilkan halaman di chat.", ephemeral=True)
            return

        async def read(code: int) -> ReaderView:
            manga = await self.open_manga(f"nhentai:{code}", adult=age_restricted(ctx.channel))
            chapters = await self.nhentai.chapters(manga.id, self.nhentai.LANG)
            return await ReaderView.open(self, ctx.author.id, manga, self.nhentai.LANG, chapters, 0, 0)

        await ctx.defer()
        if match:
            view = await read(int(match[1]))
        else:
            found = await self.nhentai.search_galleries(query)
            if not found:
                await ctx.send("Galeri nHentai yang bisa dibaca tidak ditemukan.")
                return
            rows = [(f"`{code}` **{short(title, 100)}**", title, f"Kode {code}") for code, title in found]

            async def pick(i: int) -> ReaderView:
                return await read(found[i][0])

            view = PickView(self, ctx.author.id, "### Hasil nHentai · 18+", rows, pick,
                            "Pilih galeri untuk dibaca di sini. Semua anggota kanal bisa melihat halamannya.",
                            adult_only=True)
        if not age_restricted(ctx.channel):
            view.close()
            await ctx.send("Bacaan ini hanya tersedia di kanal 18+.")
            return
        view.message = await ctx.send(view=view, files=view.files())

    @commands.hybrid_command(name="manhwa", description="Cari dan baca manhwa (Korea).")
    @app_commands.describe(judul="Judul yang dicari")
    async def manhwa(self, ctx: commands.Context, *, judul: str) -> None:
        await self._search(ctx, judul, "manhwa")

    @commands.hybrid_command(name="manhua", description="Cari dan baca manhua (Tiongkok).")
    @app_commands.describe(judul="Judul yang dicari")
    async def manhua(self, ctx: commands.Context, *, judul: str) -> None:
        await self._search(ctx, judul, "manhua")

    @manga.command(name="continue", description="Lanjutkan bacaan terakhirmu.")
    async def manga_continue(self, ctx: commands.Context) -> None:
        adult = age_restricted(ctx.channel)
        history = [entry for entry in await self.store.history(ctx.author.id) if adult or not entry.adult_only]
        if not history:
            await ctx.send(embed=theme.warning("Kamu belum membaca apa pun.", "Mulai dengan `/manga read <judul>`."),
                           ephemeral=True)
            return
        rows = []
        for n, p in enumerate(history, 1):
            spot = f"{'Ch. ' + p.number if p.number else 'Oneshot'} · hal. {p.page + 1}"
            rows.append((f"`{n:>2}` **{short(p.title, 70)}** · {spot}", f"{n}. {p.title}", spot))

        async def pick(i: int):
            progress = history[i]
            if progress.manga_id.startswith("comick:"):
                source = "komiku" if progress.lang == "id" else "mangapill"
                return await self._web_result(source, ctx.author.id, progress.title, adult=adult,
                                              notice="Sumber lama sudah diganti. Pilih kembali judul dan chapter.\n")
            api = self.api_for(progress.manga_id)
            manga = await self.open_manga(progress.manga_id, adult=adult)
            try:
                chapters = await api.chapters(manga.id, progress.lang)
            except MangaError:
                if manga.source == "MangaDex":
                    raise
                chapters = []       # the title page links to the site instead
            chapters = restore_chapters(chapters, progress)
            index = find_chapter(chapters, progress)
            if index is None:       # the chapter was taken down: let the reader choose
                return await TitleView.open(self, ctx.author.id, manga.id, adult=adult)
            return await ReaderView.open(self, ctx.author.id, manga, progress.lang, chapters, index, progress.page)
        view = PickView(self, ctx.author.id, "### 🔖 Lanjut baca", rows, pick, "Pilih judul untuk lanjut dari halaman terakhir.",
                        adult_only=adult)
        view.message = await ctx.send(view=view)

    @manga.command(name="follow", description="Ikuti judul untuk kabar chapter baru, atau lihat yang kamu ikuti.")
    @app_commands.describe(judul="Judul yang ingin diikuti (kosongkan untuk melihat daftar)")
    async def manga_follow(self, ctx: commands.Context, *, judul: Optional[str] = None) -> None:
        if judul:
            await self._search(ctx, judul)      # the title page has the follow button
            return
        follows = await self.store.follows(ctx.author.id)
        if not follows:
            await ctx.send(embed=theme.warning("Kamu belum mengikuti judul apa pun.",
                                               "Buka judul lewat `/manga read <judul>`, lalu tekan 🔔 Ikuti."),
                           ephemeral=True)
            return
        rows = [(f"`{n:>2}` **{short(f.title, 70)}** · {lang_name(f.lang)} · <#{f.channel_id}>",
                 f"{n}. {f.title}", "") for n, f in enumerate(follows, 1)]

        async def pick(i: int) -> TitleView:
            return await TitleView.open(self, ctx.author.id, follows[i].manga_id)
        view = PickView(self, ctx.author.id, "### 🔔 Judul yang kamu ikuti", rows, pick,
                        "Pilih judul untuk membaca atau berhenti mengikuti.")
        view.message = await ctx.send(view=view)

    # ---------------------------------------------------------- new chapters
    @tasks.loop(minutes=30)
    async def check_chapters(self) -> None:
        try:
            groups: dict[tuple[str, str], list[Follow]] = defaultdict(list)
            for follow in await self.store.follows():
                groups[follow.manga_id, follow.lang].append(follow)
            if not groups:
                return
            titles = await self.api.many(list({manga_id for manga_id, _ in groups}))
        except MangaError as exc:
            log.info("Chapter check skipped: %s", exc)
            return
        except Exception:
            log.exception("Chapter check failed")
            return
        allowed = {manga.id: manga for manga in titles}
        for (manga_id, lang), followers in groups.items():
            manga = allowed.get(manga_id)
            if not manga:
                continue
            try:
                await self._check(manga, lang, followers)
            except MangaError as exc:
                log.info("Chapter check of %s postponed: %s", manga.id, exc)
            except Exception:       # one bad title must not stop the others
                log.exception("Chapter check failed for %s", manga.id)

    @check_chapters.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def _check(self, manga: Manga, lang: str, follows: list[Follow]) -> None:
        chapters = await self.api.newest(manga.id, lang)
        if not chapters:
            return
        channels: dict[int, tuple[set[int], dict[tuple[str, str], Chapter]]] = {}
        for follow in follows:
            old = [c for c in chapters if c.number and c.readable_at <= follow.since]
            new = {(c.volume, c.number or c.id): c for c in chapters
                   if c.readable_at > follow.since and not any(_same(c, o) for o in old)}
            if new:
                users, found = channels.setdefault(follow.channel_id, (set(), {}))
                users.add(follow.user_id)
                found.update(new)
        # Marked before sending: a failed message is better than the same ping every 30 minutes.
        await self.store.seen(manga.id, lang, chapters[0].readable_at)
        for channel_id, (users, found) in channels.items():
            everyone = sorted(users)
            for start in range(0, len(everyone), 50):
                await self._announce(channel_id, manga, lang, everyone[start:start + 50], list(found.values())[::-1])

    async def _announce(self, channel_id: int, manga: Manga, lang: str, users: list[int],
                        chapters: list[Chapter]) -> None:
        lines = [f"• **{c.label}** {short(c.title, 60)}".rstrip() for c in chapters[-5:]]
        if len(chapters) > 5:
            lines.insert(0, f"-# {len(chapters) - 5} chapter lain")
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(discord.ui.Container(
            discord.ui.TextDisplay(f"### 🔔 Chapter baru: {short(manga.title, 100)}\n-# {manga.badge} · {lang_name(lang)}"),
            discord.ui.TextDisplay("\n".join(lines)),
            discord.ui.TextDisplay(" ".join(f"<@{user}>" for user in users)),
            discord.ui.ActionRow(ReadButton(manga.id)), accent_colour=theme.BRAND))
        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            # Only the followers: titles come from MangaDex and could contain a mention.
            mentions = discord.AllowedMentions(users=[discord.Object(user) for user in users])
            await channel.send(view=view, allowed_mentions=mentions)  # type: ignore[union-attr]
        except discord.HTTPException as exc:
            log.info("Could not announce %s in channel %s: %s", manga.id, channel_id, exc)


async def setup(bot: "Stellar") -> None:
    await bot.add_cog(MangaCog(bot))
