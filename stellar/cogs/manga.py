"""Baca manga, manhwa, dan manhua. Every command works as /name and st.name."""
from __future__ import annotations

import logging
from collections import defaultdict
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import theme
from ..manga.mangadex import Chapter, Manga, MangaDex, MangaError, lang_name
from ..manga.store import Follow, MangaStore
from ..manga.ui import RETRY, PickView, ReaderView, TitleView, find_chapter, short

if TYPE_CHECKING:
    from ..bot import Stellar

log = logging.getLogger("stellar.manga")
UUID = r"[0-9a-f-]{36}"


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
        self.store = MangaStore()

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(ReadButton)
        self.check_chapters.start()

    async def cog_unload(self) -> None:
        self.check_chapters.cancel()
        self.store.close()

    # ---------------------------------------------------------- commands
    async def _search(self, ctx: commands.Context, title: str, kind: Optional[str] = None) -> None:
        await ctx.defer()
        try:
            found = await self.api.search(title, kind)
        except MangaError as exc:
            await ctx.send(embed=theme.error(str(exc), RETRY), ephemeral=True)
            return
        if not found:
            await ctx.send(embed=theme.warning(f"{(kind or 'komik').capitalize()} itu tidak ditemukan.",
                                               "Coba judul bahasa Inggris atau judul aslinya."), ephemeral=True)
            return
        rows = []
        for n, manga in enumerate(found, 1):
            facts = " · ".join(filter(None, [manga.badge, manga.status, str(manga.year or "")]))
            lock = "" if manga.readable else " 🔒"
            rows.append((f"`{n:>2}` **{short(manga.title, 70)}**{lock}\n-# {facts}", f"{n}. {manga.title}", facts))

        async def pick(i: int) -> TitleView:
            return await TitleView.open(self, ctx.author.id, found[i].id)
        view = PickView(self, ctx.author.id, f"### 📚 Hasil untuk “{short(title, 80)}”", rows, pick,
                        "🔒 = belum ada chapter Indonesia/Inggris di MangaDex")
        view.message = await ctx.send(view=view)

    @commands.hybrid_group(name="manga", invoke_without_command=True, description="Baca manga, manhwa, dan manhua.")
    async def manga(self, ctx: commands.Context, *, judul: str) -> None:
        await self._search(ctx, judul)

    @manga.command(name="read", description="Cari dan baca manga, manhwa, atau manhua.")
    @app_commands.describe(judul="Judul yang dicari")
    async def manga_read(self, ctx: commands.Context, *, judul: str) -> None:
        await self._search(ctx, judul)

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
        history = await self.store.history(ctx.author.id)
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
            manga = await self.api.manga(progress.manga_id)
            chapters = await self.api.chapters(manga.id, progress.lang)
            index = find_chapter(chapters, progress)
            if index is None:       # the chapter was taken down: let the reader choose
                return await TitleView.open(self, ctx.author.id, manga.id)
            return await ReaderView.open(self, ctx.author.id, manga, progress.lang, chapters, index, progress.page)
        view = PickView(self, ctx.author.id, "### 🔖 Lanjut baca", rows, pick, "Pilih judul untuk lanjut dari halaman terakhir.")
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
