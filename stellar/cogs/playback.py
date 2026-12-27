"""Pemutaran dan pengaturan audio. Every command works as /name and st.name."""
from __future__ import annotations

from typing import Literal, Optional, TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import theme
from ..checks import in_voice, parse_time, playing
from ..music.player import FILTER_LABELS, LOOP_LABELS, LoopMode, fmt_time, search_tracks
from ..music.ui import SearchView

if TYPE_CHECKING:
    from ..bot import Stellar


class Playback(commands.Cog):
    def __init__(self, bot: "Stellar") -> None:
        self.bot = bot

    @commands.hybrid_command(name="play", aliases=["p"], description="Putar lagu/playlist YouTube atau Spotify, atau cari dengan judul.")
    @app_commands.describe(query="Judul lagu, atau link lagu/album/playlist YouTube atau Spotify")
    @in_voice()
    async def play(self, ctx: commands.Context, *, query: str) -> None:
        await ctx.defer()
        await ctx.send(embed=await self.bot.enqueue(ctx.guild, ctx.author, ctx.channel, query))

    @commands.hybrid_command(name="playnext", aliases=["pn"], description="Tambahkan lagu agar diputar setelah lagu ini.")
    @app_commands.describe(query="Judul lagu, atau link YouTube/Spotify")
    @in_voice()
    async def playnext(self, ctx: commands.Context, *, query: str) -> None:
        await ctx.defer()
        await ctx.send(embed=await self.bot.enqueue(ctx.guild, ctx.author, ctx.channel, query, front=True))

    @commands.hybrid_command(name="search", description="Cari 10 hasil YouTube lalu pilih yang mau diputar.")
    @app_commands.describe(query="Kata kunci pencarian")
    @in_voice()
    async def search(self, ctx: commands.Context, *, query: str) -> None:
        await ctx.defer()
        try:
            tracks = await search_tracks(query, 10)
        except Exception:
            await ctx.send(embed=theme.error("YouTube sedang tidak bisa dihubungi.", "Coba lagi beberapa saat lagi."))
            return
        if not tracks:
            await ctx.send(embed=theme.warning(f"Tidak ada hasil untuk “{query[:200]}”.",
                                               "Coba kata kunci lain, misalnya judul + nama artis."))
            return
        view = SearchView(tracks, query, ctx.author.id)
        view.message = await ctx.send(view=view)

    @commands.hybrid_command(name="join", description="Masuk ke voice channel kamu.")
    @in_voice()
    async def join(self, ctx: commands.Context) -> None:
        voice = await self.bot.connect_to(ctx.author)
        self.bot.get_player(ctx.guild).text_channel = ctx.channel
        self.bot.get_player(ctx.guild).schedule_idle()
        await ctx.send(embed=theme.success(f"✨ Stellar masuk ke **{voice.channel.name}**."))

    @commands.hybrid_command(name="pause", description="Jeda pemutaran.")
    @in_voice()
    @playing()
    async def pause(self, ctx: commands.Context) -> None:
        player = self.bot.get_player(ctx.guild)
        if player.is_paused:
            await ctx.send(embed=theme.warning("Lagu sudah dijeda.", "Pakai `/resume` untuk melanjutkan."), ephemeral=True)
            return
        player.toggle_pause()
        await self.bot.refresh_panel(player)
        await ctx.send(embed=theme.success(f"⏸️ Dijeda oleh {ctx.author.mention}"))

    @commands.hybrid_command(name="resume", description="Lanjutkan pemutaran.")
    @in_voice()
    @playing()
    async def resume(self, ctx: commands.Context) -> None:
        player = self.bot.get_player(ctx.guild)
        if not player.is_paused:
            await ctx.send(embed=theme.warning("Lagu tidak sedang dijeda."), ephemeral=True)
            return
        player.toggle_pause()
        await self.bot.refresh_panel(player)
        await ctx.send(embed=theme.success(f"▶️ Dilanjutkan oleh {ctx.author.mention}"))

    @commands.hybrid_command(name="skip", aliases=["s", "next"], description="Lewati lagu saat ini.")
    @in_voice()
    @playing()
    async def skip(self, ctx: commands.Context) -> None:
        player = self.bot.get_player(ctx.guild)
        title = discord.utils.escape_markdown(player.current.title) if player.current else "lagu"
        player.skip()
        await ctx.send(embed=theme.success(f"⏭️ **{title}** dilewati · oleh {ctx.author.mention}"))

    @commands.hybrid_command(name="skipto", description="Lompat ke nomor lagu tertentu di antrean.")
    @app_commands.describe(position="Nomor lagu di antrean")
    @in_voice()
    async def skipto(self, ctx: commands.Context, position: int) -> None:
        track = self.bot.get_player(ctx.guild).skip_to(position)
        if not track:
            await ctx.send(embed=theme.error(f"Nomor **{position}** tidak ada di antrean.", "Cek nomornya dengan `/queue`."),
                           ephemeral=True)
            return
        await ctx.send(embed=theme.success(f"⏭️ Lompat ke **{discord.utils.escape_markdown(track.title)}**."))

    @commands.hybrid_command(name="previous", aliases=["prev", "back"], description="Putar lagu sebelumnya.")
    @in_voice()
    async def previous(self, ctx: commands.Context) -> None:
        await ctx.defer()
        track = await self.bot.get_player(ctx.guild).previous()
        if not track:
            await ctx.send(embed=theme.warning("Belum ada lagu sebelumnya."), ephemeral=True)
            return
        await ctx.send(embed=theme.success(f"⏮️ Memutar ulang **{discord.utils.escape_markdown(track.title)}**."))

    @commands.hybrid_command(name="replay", description="Ulang lagu saat ini dari awal.")
    @in_voice()
    @playing()
    async def replay(self, ctx: commands.Context) -> None:
        await ctx.defer()
        await self.bot.get_player(ctx.guild).seek(0)
        await ctx.send(embed=theme.success("🔄 Diulang dari awal."))

    @commands.hybrid_command(name="seek", description="Lompat ke menit tertentu, mis. 1:30 atau 90.")
    @app_commands.describe(time="Posisi, format detik atau m:ss")
    @in_voice()
    @playing()
    async def seek(self, ctx: commands.Context, time: str) -> None:
        seconds = parse_time(time)
        if seconds is None:
            await ctx.send(embed=theme.error(f"`{time}` bukan format waktu.", "Tulis dalam detik atau m:ss, contoh `90` atau `1:30`."),
                           ephemeral=True)
            return
        await ctx.defer()
        await self.bot.get_player(ctx.guild).seek(seconds)
        await ctx.send(embed=theme.success(f"⏩ Lompat ke `{fmt_time(seconds)}`."))

    @commands.hybrid_command(name="forward", aliases=["ff"], description="Maju beberapa detik (default 10).")
    @in_voice()
    @playing()
    async def forward(self, ctx: commands.Context, seconds: int = 10) -> None:
        await ctx.defer()
        player = self.bot.get_player(ctx.guild)
        await player.seek(player.position + seconds)
        await ctx.send(embed=theme.success(f"⏩ +{seconds} detik."))

    @commands.hybrid_command(name="rewind", aliases=["rw"], description="Mundur beberapa detik (default 10).")
    @in_voice()
    @playing()
    async def rewind(self, ctx: commands.Context, seconds: int = 10) -> None:
        await ctx.defer()
        player = self.bot.get_player(ctx.guild)
        await player.seek(max(0.0, player.position - seconds))
        await ctx.send(embed=theme.success(f"⏪ -{seconds} detik."))

    @commands.hybrid_command(name="stop", description="Hentikan musik dan kosongkan antrean.")
    @in_voice()
    async def stop(self, ctx: commands.Context) -> None:
        player = self.bot.get_player(ctx.guild)

        async def do_stop() -> str:
            player.stop()
            await self.bot.refresh_panel(player, finished=True)
            return "⏹️ Musik dihentikan dan antrean dikosongkan."
        await theme.confirm(ctx, f"Hentikan musik dan hapus **{len(player.queue)} lagu** di antrean?", do_stop,
                            "Ya, hentikan")

    @commands.hybrid_command(name="leave", aliases=["dc", "disconnect"], description="Keluar dari voice channel.")
    async def leave(self, ctx: commands.Context) -> None:
        if not ctx.guild or not ctx.guild.voice_client:
            await ctx.send(embed=theme.warning("Stellar tidak sedang berada di voice channel."), ephemeral=True)
            return
        await self.bot.disconnect_player(ctx.guild)
        await ctx.send(embed=theme.success("👋 Stellar keluar dari voice channel."))

    @commands.hybrid_command(name="volume", aliases=["vol"], description="Atur volume 0–150%.")
    @app_commands.describe(percent="Volume dalam persen (0–150)")
    @in_voice()
    async def volume(self, ctx: commands.Context, percent: Optional[int] = None) -> None:
        player = self.bot.get_player(ctx.guild)
        if percent is None:
            await ctx.send(embed=theme.notice(f"🔊 Volume saat ini **{round(player.volume * 100)}%**.", hint="Ubah dengan `/volume <0-150>`."), ephemeral=True)
            return
        player.set_volume(percent)
        await self.bot.refresh_panel(player)
        await ctx.send(embed=theme.success(f"🔊 Volume diatur ke {round(player.volume * 100)}%."))

    @commands.hybrid_command(name="loop", description="Ulang lagu ini, seluruh antrean, atau matikan.")
    @app_commands.describe(mode="off, track, atau queue (kosongkan untuk berganti mode)")
    @in_voice()
    async def loop(self, ctx: commands.Context, mode: Optional[Literal["off", "track", "queue"]] = None) -> None:
        player = self.bot.get_player(ctx.guild)
        if mode:
            player.loop_mode = LoopMode(mode)
        else:
            player.cycle_loop()
        await self.bot.refresh_panel(player)
        await ctx.send(embed=theme.success(f"🔁 Loop: **{LOOP_LABELS[player.loop_mode]}**."))

    @commands.hybrid_command(name="autoplay", description="Putar lagu terkait otomatis saat antrean habis.")
    @in_voice()
    async def autoplay(self, ctx: commands.Context) -> None:
        player = self.bot.get_player(ctx.guild)
        player.autoplay = not player.autoplay
        await self.bot.refresh_panel(player)
        await ctx.send(embed=theme.success(f"♾️ Autoplay **{'aktif' if player.autoplay else 'mati'}**."))

    @commands.hybrid_command(name="filter", description="Efek audio: bassboost, nightcore, vaporwave, 8d, karaoke.")
    @app_commands.describe(name="Nama filter")
    @in_voice()
    @playing()
    async def filter_(self, ctx: commands.Context,
                      name: Literal["off", "bassboost", "nightcore", "vaporwave", "8d", "karaoke"]) -> None:
        await ctx.defer()
        await self.bot.get_player(ctx.guild).set_filter(name)
        await ctx.send(embed=theme.success(f"🎚️ Filter: **{FILTER_LABELS[name]}**."))


async def setup(bot: "Stellar") -> None:
    await bot.add_cog(Playback(bot))
