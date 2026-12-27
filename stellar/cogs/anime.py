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




def media_link(media: dict) -> str:
    kind = "manga" if media.get("type") == "MANGA" else "anime"
    return f"[{short(title(media), 120)}](https://anilist.co/{kind}/{media['id']})"




def image_card(text: str, url: str | None):
    view = discord.ui.LayoutView(timeout=None)
    display = (discord.ui.Section(text, accessory=discord.ui.Thumbnail(url))
               if url and url.startswith("https://s4.anilist.co/") else discord.ui.TextDisplay(text))
    view.add_item(discord.ui.Container(display, accent_colour=theme.BRAND))
    return view




class AnimeCog(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot
        self.api = AniList(bot.session)
        self.themes = AnimeThemes(bot.session)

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


async def setup(bot) -> None:
    await bot.add_cog(AnimeCog(bot))
