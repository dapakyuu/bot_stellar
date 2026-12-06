"""Bantuan. Every command works as /name and st.name."""
from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord.ext import commands

from ..config import PREFIX

if TYPE_CHECKING:
    from ..bot import Stellar


class General(commands.Cog):
    def __init__(self, bot: "Stellar") -> None:
        self.bot = bot

    @commands.hybrid_command(name="help", description="Lihat daftar perintah Stellar.")
    async def help_command(self, ctx: commands.Context) -> None:
        p = PREFIX
        embed = discord.Embed(title="✨ Stellar — Music & Karaoke", color=0x5865F2,
                              description=f"Semua perintah bisa dipakai sebagai `/perintah` atau `{p}perintah`.\n"
                                          "Media player muncul otomatis saat lagu diputar.")
        embed.add_field(name="🎵 Putar", inline=False, value=(
            "`play <judul/URL/playlist>` putar atau tambah ke antrean\n"
            "`playnext <…>` sisipkan setelah lagu ini · `search <kata>` pilih dari 10 hasil\n"
            "`join` · `leave` · `nowplaying` pindahkan player ke bawah chat"))
        embed.add_field(name="🎛️ Kontrol", inline=False, value=(
            "`pause` · `resume` · `skip` · `skipto <no>` · `previous` · `replay` · `stop`\n"
            "`seek <1:30>` · `forward [detik]` · `rewind [detik]`\n"
            "`volume <0-150>` · `loop [off/track/queue]` · `autoplay` · "
            "`filter <bassboost/nightcore/vaporwave/8d/karaoke/off>`"))
        embed.add_field(name="📜 Antrean", inline=False, value=(
            "`queue` · `remove <no>` · `move <dari> <ke>` · `shuffle` · `clear`"))
        embed.add_field(name="🎤 Lirik & Karaoke", inline=False, value=(
            "`lyrics [judul]` lirik + romaji, pilih hasil, cari manual\n"
            "`karaoke` lirik berjalan sesuai lagu, atur offset ±0.5s\n"
            "Sumber: LRCLIB, syncedlyrics, Better Lyrics, YouTube Music, Genius, YouTube CC, MusicBrainz, SimpMusic"))
        embed.set_footer(text="Tip: tombol 🎤 di media player membuka karaoke untuk lagu yang sedang diputar.")
        await ctx.send(embed=embed)


async def setup(bot: "Stellar") -> None:
    await bot.add_cog(General(bot))
