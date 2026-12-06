"""Lirik dan karaoke. Every command works as /name and st.name."""
from __future__ import annotations

from typing import Optional, TYPE_CHECKING

from discord import app_commands
from discord.ext import commands

from .. import theme
from ..checks import playing

if TYPE_CHECKING:
    from ..bot import Stellar


class Lyrics(commands.Cog):
    def __init__(self, bot: "Stellar") -> None:
        self.bot = bot

    @commands.hybrid_command(name="lyrics", aliases=["ly", "lirik"], description="Buka panel lirik + romaji (lagu saat ini atau cari judul).")
    @app_commands.describe(query="Opsional: judul lagu yang ingin dicari")
    async def lyrics(self, ctx: commands.Context, *, query: Optional[str] = None) -> None:
        if not ctx.guild:
            return
        player = self.bot.get_player(ctx.guild)
        if not query and not player.current:
            await ctx.send(embed=theme.warning("Belum ada lagu yang diputar.",
                                               "Putar lagu dulu, atau beri judul: `/lyrics GHOST Hoshimachi Suisei`."),
                           ephemeral=True)
            return
        if ctx.interaction:
            await ctx.send(embed=theme.notice("🎤 Membuka panel lirik…"), ephemeral=True)
        await self.bot.open_lyrics(ctx.channel, player, karaoke=False, query=query)

    @commands.hybrid_command(name="karaoke", aliases=["k"], description="Panel karaoke: lirik berjalan mengikuti lagu.")
    @playing()
    async def karaoke(self, ctx: commands.Context) -> None:
        if ctx.interaction:
            await ctx.send(embed=theme.notice("🎙️ Membuka panel karaoke…"), ephemeral=True)
        await self.bot.open_lyrics(ctx.channel, self.bot.get_player(ctx.guild), karaoke=True)


async def setup(bot: "Stellar") -> None:
    await bot.add_cog(Lyrics(bot))
