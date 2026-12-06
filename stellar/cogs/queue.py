"""Antrean dan media player. Every command works as /name and st.name."""
from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import theme
from ..checks import in_voice, playing
from ..music.ui import QueueView

if TYPE_CHECKING:
    from ..bot import Stellar


class Queue(commands.Cog):
    def __init__(self, bot: "Stellar") -> None:
        self.bot = bot

    @commands.hybrid_command(name="queue", aliases=["q"], description="Lihat antrean lagu.")
    async def queue(self, ctx: commands.Context) -> None:
        if not ctx.guild:
            return
        view = QueueView(self.bot.get_player(ctx.guild), ctx.author.id)
        view.message = await ctx.send(view=view)

    @commands.hybrid_command(name="nowplaying", aliases=["np", "player"], description="Tampilkan media player di bawah chat.")
    @playing()
    async def nowplaying(self, ctx: commands.Context) -> None:
        player = self.bot.get_player(ctx.guild)
        player.text_channel = ctx.channel
        if ctx.interaction:
            await ctx.send(embed=theme.success("🎶 Media player dipindahkan ke sini."), ephemeral=True)
        await self.bot.send_panel(player)

    @commands.hybrid_command(name="remove", aliases=["rm"], description="Hapus lagu dari antrean berdasarkan nomor.")
    @app_commands.describe(position="Nomor lagu di antrean")
    @in_voice()
    async def remove(self, ctx: commands.Context, position: int) -> None:
        player = self.bot.get_player(ctx.guild)
        if not 1 <= position <= len(player.queue):
            await ctx.send(embed=theme.error(f"Nomor **{position}** tidak ada di antrean.",
                                             f"Antrean berisi {len(player.queue)} lagu. Cek nomornya dengan `/queue`."),
                           ephemeral=True)
            return
        track = player.queue[position - 1]
        del player.queue[position - 1]
        await self.bot.refresh_panel(player)
        await ctx.send(embed=theme.success(f"🗑️ **{discord.utils.escape_markdown(track.title)}** dihapus dari antrean."))

    @commands.hybrid_command(name="move", description="Pindahkan posisi lagu di antrean.")
    @app_commands.describe(source="Nomor lagu sekarang", target="Nomor tujuan")
    @in_voice()
    async def move(self, ctx: commands.Context, source: int, target: int) -> None:
        player = self.bot.get_player(ctx.guild)
        size = len(player.queue)
        if not (1 <= source <= size and 1 <= target <= size):
            await ctx.send(embed=theme.error("Nomor antrean di luar jangkauan.",
                                             f"Pakai nomor 1–{size}. Cek urutannya dengan `/queue`."), ephemeral=True)
            return
        track = player.queue[source - 1]
        del player.queue[source - 1]
        player.queue.insert(target - 1, track)
        await self.bot.refresh_panel(player)
        await ctx.send(embed=theme.success(f"↕️ **{discord.utils.escape_markdown(track.title)}** dipindah ke posisi #{target}."))

    @commands.hybrid_command(name="shuffle", description="Acak urutan antrean.")
    @in_voice()
    async def shuffle(self, ctx: commands.Context) -> None:
        player = self.bot.get_player(ctx.guild)
        count = player.shuffle()
        await self.bot.refresh_panel(player)
        await ctx.send(embed=theme.success(f"🔀 {count} lagu diacak."))

    @commands.hybrid_command(name="clear", description="Kosongkan antrean tanpa menghentikan lagu saat ini.")
    @in_voice()
    async def clear(self, ctx: commands.Context) -> None:
        player = self.bot.get_player(ctx.guild)
        if not player.queue:
            await ctx.send(embed=theme.warning("Antrean sudah kosong."), ephemeral=True)
            return

        async def do_clear() -> str:
            count = len(player.queue)
            player.queue.clear()
            await self.bot.refresh_panel(player)
            return f"🧹 {count} lagu dihapus dari antrean."
        await theme.confirm(ctx, f"Hapus **{len(player.queue)} lagu** dari antrean?", do_clear, "Ya, kosongkan")


async def setup(bot: "Stellar") -> None:
    await bot.add_cog(Queue(bot))
