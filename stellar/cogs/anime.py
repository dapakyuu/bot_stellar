"""Anime catalogue, schedules, scene lookup, quizzes, and collections."""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import quote

import discord
from discord.ext import commands, tasks

from .. import theme
from ..anime.anilist import AniList, title, visible
from ..anime.animethemes import AnimeThemes
from ..anime.store import AnimeStore
from ..checks import age_restricted
from ..http import ServiceError
from ..manga.ui import short

log = logging.getLogger("stellar.anime")
WIB = timezone(timedelta(hours=7), "WIB")
Kind = Literal["anime", "manga"]
ReadingStatus = Literal["ingin", "sedang", "selesai"]
READING_STATUS = {"ingin": "Ingin dibaca", "sedang": "Sedang dibaca", "selesai": "Selesai"}
STATUS = {
    "FINISHED": "Tamat", "RELEASING": "Sedang tayang", "NOT_YET_RELEASED": "Belum tayang",
    "CANCELLED": "Dibatalkan", "HIATUS": "Hiatus",
}


def answer_key(value: str) -> str:
    decoded = unicodedata.normalize("NFKD", value.casefold())
    return "".join(c for c in decoded if c.isalnum())


def media_link(media: dict) -> str:
    kind = "manga" if media.get("type") == "MANGA" else "anime"
    return f"[{short(title(media), 120)}](https://anilist.co/{kind}/{media['id']})"




def image_card(text: str, url: str | None):
    view = discord.ui.LayoutView(timeout=None)
    display = (discord.ui.Section(text, accessory=discord.ui.Thumbnail(url))
               if url and url.startswith("https://s4.anilist.co/") else discord.ui.TextDisplay(text))
    view.add_item(discord.ui.Container(display, accent_colour=theme.BRAND))
    return view


@dataclass
class QuizRound:
    keys: set[str]
    name: str
    expires: float
    timer: asyncio.Task | None = None


class AnimeCog(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot
        self.api = AniList(bot.session)
        self.themes = AnimeThemes(bot.session)
        self.store = AnimeStore()
        self.rounds: dict[int, QuizRound | None] = {}

    async def cog_unload(self) -> None:
        for round_ in self.rounds.values():
            if round_ and round_.timer:
                round_.timer.cancel()
        self.rounds.clear()
        await self.store.close()

    async def _find(self, ctx: commands.Context, name: str, kind: str = "ANIME", adult_only: bool = False):
        allowed = age_restricted(ctx.channel)
        if adult_only and not allowed:
            raise ServiceError("Pencarian khusus dewasa hanya tersedia di kanal 18+.")
        if not name.strip():
            raise ServiceError("Masukkan judul yang ingin dicari.")
        adult = True if adult_only else None if allowed else False
        return await self.api.search(name, kind, adult)

    @commands.hybrid_command(description="Cari informasi anime di AniList.")
    async def anime(self, ctx: commands.Context, judul: str, dewasa: bool = False) -> None:
        await ctx.defer()
        media = await self._find(ctx, judul, adult_only=dewasa)
        if not media:
            await ctx.send(embed=theme.warning("Anime tidak ditemukan."), ephemeral=True)
            return
        studios = ", ".join(node["name"] for node in media["studios"]["nodes"])
        genres = ", ".join(media.get("genres") or [])
        status = STATUS.get(media.get("status"), "–")
        description = re.sub(r"</?[A-Za-z][^>]*>", " ", media.get("description") or "")
        text = (f"### {media_link(media)}\n{status} · {media.get('episodes') or '–'} episode"
                f" · {media.get('averageScore') or '–'}/100\n"
                f"-# Studio: {short(studios or '–', 180)} · Genre: {short(genres or '–', 160)}\n"
                f"{short(description, 1800)}")
        await ctx.send(view=image_card(text, (media.get("coverImage") or {}).get("large")))

    @commands.hybrid_command(description="Lihat lagu pembuka dan penutup sebuah anime.")
    async def animesong(self, ctx: commands.Context, *, judul: str) -> None:
        await ctx.defer()
        anime = await self._find(ctx, judul)
        if not anime:
            await ctx.send(embed=theme.warning("Anime tidak ditemukan."), ephemeral=True)
            return
        rows = await self.themes.themes(anime["id"])
        if not rows:
            await ctx.send(embed=theme.warning("Daftar OP/ED anime ini belum ada di AnimeThemes."), ephemeral=True)
            return
        view = theme.TimeoutLayout(owner_id=ctx.author.id)
        menu = discord.ui.Select(placeholder="Pilih lagu pembuka atau penutup", options=[
            discord.SelectOption(label=label[:100], value=str(i)) for i, (label, _, _) in enumerate(rows[:25])
        ])

        async def show_song(interaction: discord.Interaction) -> None:
            label, _, url = rows[int(menu.values[0])]
            await interaction.response.send_message(view=theme.card(f"[{short(label, 140)}]({url})"), ephemeral=True)

        menu.callback = show_song
        view.add_item(discord.ui.Container(discord.ui.TextDisplay(f"### OP/ED · {short(title(anime), 140)}"),
                                           discord.ui.ActionRow(menu), accent_colour=theme.BRAND))
        view.message = await ctx.send(view=view)

    @commands.hybrid_command(description="Tebak anime dari judul lagu OP/ED.")
    @commands.guild_only()
    async def animequiz(self, ctx: commands.Context) -> None:
        await self._start_quiz(ctx, "anime")

    @commands.hybrid_command(description="Tebak judul manga atau karakter dari gambar.")
    @commands.guild_only()
    async def mangaquiz(self, ctx: commands.Context, mode: Literal["cover", "karakter"] = "cover") -> None:
        await self._start_quiz(ctx, mode)

    async def _start_quiz(self, ctx: commands.Context, mode: str) -> None:
        channel_id = ctx.channel.id
        if channel_id in self.rounds:
            raise ServiceError("Masih ada kuis aktif di kanal ini.")
        player = self.bot.players.get(ctx.guild.id)
        if mode == "anime" and player and player.is_active:
            raise ServiceError("Tunggu sampai musik berhenti sebelum memulai kuis anime.")
        self.rounds[channel_id] = None
        try:
            await ctx.defer()
            pool = await self.api.pool(random.randint(1, 5), "ANIME" if mode == "anime" else "MANGA")
            random.shuffle(pool)
            options = await self._quiz_options(mode, pool)
            if not options:
                raise ServiceError("Soal kuis sedang tidak tersedia.")
            prompt, image, name, aliases = options
            await ctx.send(view=image_card(f"### Kuis · 45 detik\n{prompt}\n-# Ketik jawaban di kanal ini.", image))
            round_ = QuizRound({answer_key(alias) for alias in aliases if alias}, name, time.monotonic() + 45)
            self.rounds[channel_id] = round_
            round_.timer = asyncio.create_task(self._expire(ctx.channel, round_))
        finally:
            if self.rounds.get(channel_id) is None:
                self.rounds.pop(channel_id, None)

    async def _quiz_options(self, mode: str, pool: list[dict]):
        for media in pool[:5]:
            name = title(media)
            aliases = [*media["title"].values(), *(media.get("synonyms") or [])]
            if mode == "anime":
                songs = await self.themes.themes(media["id"])
                if songs:
                    label, _, _ = random.choice(songs)
                    return f"Apa judul anime dari lagu **{short(label, 160)}**?", None, name, aliases
            elif mode == "cover":
                image = (media.get("coverImage") or {}).get("large") or ""
                if image.startswith("https://s4.anilist.co/"):
                    return "Apa judul manga pada sampul ini?", image, name, aliases
            else:
                for person in media["characters"]["nodes"]:
                    image = (person.get("image") or {}).get("large") or ""
                    if person["name"].get("full") and image.startswith("https://s4.anilist.co/"):
                        name = person["name"]["full"]
                        return "Siapa nama karakter ini?", image, name, list(person["name"].values())
        return None

    async def _expire(self, channel, round_: QuizRound) -> None:
        await asyncio.sleep(max(0, round_.expires - time.monotonic()))
        if self.rounds.get(channel.id) is round_:
            self.rounds.pop(channel.id)
            try:
                await channel.send(view=theme.card(f"Waktu habis. Jawabannya **{short(round_.name, 120)}**."))
            except discord.HTTPException:
                log.info("Could not send quiz timeout to channel %s", channel.id)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not message.guild or message.author.bot:
            return
        round_ = self.rounds.get(message.channel.id)
        if not round_ or time.monotonic() >= round_.expires:
            return
        guess = answer_key(message.content)
        if not guess or guess not in round_.keys:
            return
        # Claim before the first await so a second correct message cannot award another point.
        self.rounds.pop(message.channel.id)
        if round_.timer:
            round_.timer.cancel()
        await self.store.point(message.guild.id, message.author.id)
        await message.channel.send(view=theme.card(
            f"**{short(message.author.display_name, 80)}** benar! Jawabannya **{short(round_.name, 120)}**. +1 poin",
            theme.SUCCESS))

    @commands.hybrid_command(description="Lihat papan skor kuis di server ini.")
    @commands.guild_only()
    async def quizscore(self, ctx: commands.Context) -> None:
        await ctx.defer()
        rows = await self.store.scores(ctx.guild.id)
        lines = "\n".join(f"{i}. <@{user}> · {points} poin" for i, (user, points) in enumerate(rows, 1))
        await ctx.send(view=theme.card(f"### Papan skor kuis\n{lines or 'Belum ada poin.'}"))


async def setup(bot) -> None:
    await bot.add_cog(AnimeCog(bot))
