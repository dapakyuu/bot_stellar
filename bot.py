"""Stellar: a Discord music and karaoke bot.

Every command is a hybrid command: use `st.command` or `/command`.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Literal, Optional
from urllib.parse import urlparse

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

load_dotenv()

from lyrics import LyricsClient  # noqa: E402  (modules read .env at import)
from lyrics_ui import LyricsPanel  # noqa: E402
from music import (FILTER_LABELS, LOOP_LABELS, MAX_QUEUE, GuildPlayer, LoopMode, Track,  # noqa: E402
                   extract_tracks, fmt_time, search_tracks)
from ui import PlayerView, QueueView, SearchView, player_embed, render_card  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("stellar")

TOKEN = os.getenv("DISCORD_TOKEN")
PREFIX = os.getenv("COMMAND_PREFIX", "st.")
ALONE_TIMEOUT = int(os.getenv("ALONE_TIMEOUT", "120"))


YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}


def is_allowed_query(query: str) -> bool:
    """Plain text becomes a YouTube search; URLs must point to YouTube."""
    query = query.strip()
    if not re.match(r"^[a-z][a-z0-9+.-]*://", query, re.I):
        return not query.lower().startswith(("ytsearch", "file:"))  # block yt-dlp prefixes
    return (urlparse(query).hostname or "").lower() in YOUTUBE_HOSTS


class Stellar(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True  # needed only for st. prefix commands
        intents.voice_states = True
        super().__init__(command_prefix=commands.when_mentioned_or(PREFIX), intents=intents,
                         help_command=None, case_insensitive=True,
                         allowed_mentions=discord.AllowedMentions.none())
        self.players: dict[int, GuildPlayer] = {}
        self.lyrics_panels: dict[int, LyricsPanel] = {}
        self.session: Optional[aiohttp.ClientSession] = None
        self.lyrics: LyricsClient  # set in setup_hook
        self._connect_locks: dict[int, asyncio.Lock] = {}

    # ---------------------------------------------------------- setup
    async def setup_hook(self) -> None:
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        self.lyrics = LyricsClient(self.session)
        self.add_view(PlayerView())  # persistent buttons survive restarts
        guild_id = os.getenv("DISCORD_GUILD_ID")
        if guild_id:
            guild = discord.Object(id=int(guild_id))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            log.info("Synced slash commands to development guild %s", guild_id)
        else:
            await self.tree.sync()
            log.info("Synced global slash commands")
        self.panel_updater.start()

    async def close(self) -> None:
        for panel in list(self.lyrics_panels.values()):
            await panel.close()
        if self.session:
            await self.session.close()
        await super().close()

    def get_player(self, guild: discord.Guild) -> GuildPlayer:
        player = self.players.get(guild.id)
        if not player:
            player = self.players[guild.id] = GuildPlayer(guild, self)
        return player

    # ---------------------------------------------------------- player hooks
    async def on_track_start(self, player: GuildPlayer, restarted: bool) -> None:
        if restarted:
            await self.refresh_panel(player)
        else:
            await self.send_panel(player)

    async def on_queue_end(self, player: GuildPlayer) -> None:
        await self.refresh_panel(player, finished=True)

    async def on_track_error(self, player: GuildPlayer, track: Track, error: Exception) -> None:
        if player.text_channel:
            reason = str(error).replace("ERROR: ", "")[:300]
            await player.text_channel.send(f"⚠️ Tidak dapat memutar **{discord.utils.escape_markdown(track.title)}**,"
                                           f" lanjut ke lagu berikutnya.\n-# {reason}")

    async def on_idle_leave(self, player: GuildPlayer) -> None:
        if player.text_channel:
            await player.text_channel.send("💤 Stellar keluar karena tidak ada aktivitas.")
        await self.disconnect_player(player.guild)

    # ---------------------------------------------------------- panel
    async def _card(self, track: Track) -> tuple[discord.File, int]:
        art = None
        if track.thumbnail and self.session:
            try:
                async with self.session.get(track.thumbnail) as response:
                    if response.status == 200:
                        art = await response.read()
            except (aiohttp.ClientError, asyncio.TimeoutError):
                pass
        buffer, accent = await asyncio.to_thread(render_card, art, track)
        return discord.File(buffer, filename="card.png"), accent

    async def send_panel(self, player: GuildPlayer) -> None:
        """Post a fresh player at the bottom of the channel and remove the old one."""
        if not player.text_channel or not player.current:
            return
        file, player.accent = await self._card(player.current)
        old, player.panel_message = player.panel_message, None
        if old:
            try:
                await old.delete()
            except discord.HTTPException:
                pass
        try:
            player.panel_message = await player.text_channel.send(
                embed=player_embed(player), view=PlayerView(player), file=file)
        except discord.HTTPException as exc:
            log.warning("Could not send player panel: %s", exc)

    async def refresh_panel(self, player: GuildPlayer, finished: bool = False) -> None:
        message = player.panel_message
        if not message:
            return
        try:
            if finished or not player.current:
                await message.edit(embed=player_embed(player), view=None, attachments=[])
                player.panel_message = None
            else:
                await message.edit(embed=player_embed(player), view=PlayerView(player))
        except discord.NotFound:
            player.panel_message = None
        except discord.HTTPException as exc:
            log.info("Panel refresh failed: %s", exc)

    @tasks.loop(seconds=15)
    async def panel_updater(self) -> None:
        for player in list(self.players.values()):
            try:
                if player.current and player.panel_message and player.is_active:
                    await self.refresh_panel(player)
            except Exception:
                log.exception("Panel update failed")

    @panel_updater.before_loop
    async def _wait_ready(self) -> None:
        await self.wait_until_ready()

    # ---------------------------------------------------------- lyrics
    async def open_lyrics(self, channel, player: GuildPlayer, karaoke: bool = True,
                          query: Optional[str] = None) -> None:
        old = self.lyrics_panels.pop(player.guild.id, None)
        if old:
            await old.close(delete=True)
        panel = LyricsPanel(self, player, channel, karaoke=karaoke)
        self.lyrics_panels[player.guild.id] = panel
        await panel.start(query)

    async def drop_lyrics_panel(self, panel: LyricsPanel, delete: bool = False) -> None:
        if self.lyrics_panels.get(panel.player.guild.id) is panel:
            del self.lyrics_panels[panel.player.guild.id]
        await panel.close(delete=delete)

    # ---------------------------------------------------------- voice
    async def connect_to(self, member: discord.Member) -> Optional[discord.VoiceClient]:
        """Join the member's channel; never steal the bot from an active session elsewhere."""
        if not member.voice or not member.voice.channel:
            return None
        channel = member.voice.channel
        lock = self._connect_locks.setdefault(member.guild.id, asyncio.Lock())
        async with lock:
            voice = member.guild.voice_client
            if voice and voice.channel != channel:
                player = self.players.get(member.guild.id)
                if player and player.is_active:
                    return None
                await voice.move_to(channel)  # type: ignore[union-attr]
            elif not voice:
                voice = await channel.connect(self_deaf=True)
        return voice  # type: ignore[return-value]

    async def disconnect_player(self, guild: discord.Guild) -> None:
        player = self.players.pop(guild.id, None)
        if player:
            player.stop()
            player.cancel_idle()
            await self.refresh_panel(player, finished=True)
        panel = self.lyrics_panels.pop(guild.id, None)
        if panel:
            await panel.close()
        if guild.voice_client:
            await guild.voice_client.disconnect(force=True)

    async def enqueue(self, guild: discord.Guild, member: discord.Member, channel, query: str,
                      front: bool = False) -> str:
        """Shared by /play, /playnext, the search menu and the Add song button."""
        if not is_allowed_query(query):
            return "Hanya link YouTube (youtube.com / youtu.be) atau kata pencarian yang didukung."
        if not await self.connect_to(member):
            return "Masuk ke voice channel kamu dulu (Stellar mungkin sedang dipakai di channel lain)."
        player = self.get_player(guild)
        player.text_channel = channel
        space = MAX_QUEUE - len(player.queue)
        if space <= 0:
            return f"Antrean penuh (maksimum {MAX_QUEUE} lagu)."
        try:
            playlist, tracks = await extract_tracks(query.strip(), space, member.display_name, member.id)
        except Exception as exc:
            log.info("Extraction failed for %r: %s", query, exc)
            return f"YouTube tidak dapat memproses permintaan itu.\n-# {str(exc).replace('ERROR: ', '')[:300]}"
        if not tracks:
            return "Tidak ada lagu yang ditemukan."
        if front:
            player.queue.extendleft(reversed(tracks))
        else:
            player.queue.extend(tracks)
        asyncio.create_task(player.play_next())
        name = discord.utils.escape_markdown(tracks[0].title)
        if playlist or len(tracks) > 1:
            label = discord.utils.escape_markdown(playlist or "playlist")
            note = f" (dibatasi {space} karena antrean maksimum {MAX_QUEUE})" if len(tracks) == space else ""
            return f"📃 **{len(tracks)} lagu** dari **{label}** ditambahkan{note}."
        where = "diputar berikutnya" if front else f"posisi #{len(player.queue)}" if player.current else "diputar"
        return f"➕ **{name}** · `{fmt_time(tracks[0].duration)}` · {where}"

    # ---------------------------------------------------------- events
    async def on_ready(self) -> None:
        log.info("Stellar online as %s (%s)", self.user, self.user.id if self.user else "?")
        await self.change_presence(activity=discord.Activity(type=discord.ActivityType.listening,
                                                             name=f"/play · {PREFIX}help"))

    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState,
                                    after: discord.VoiceState) -> None:
        guild = member.guild
        if self.user and member.id == self.user.id:
            if before.channel and not after.channel and guild.id in self.players:
                await self.disconnect_player(guild)  # kicked or disconnected manually
            return
        voice = guild.voice_client
        player = self.players.get(guild.id)
        if not voice or not player:
            return
        humans = [m for m in voice.channel.members if not m.bot]  # type: ignore[union-attr]
        if not humans:
            player.schedule_idle(ALONE_TIMEOUT)
        elif player.is_active:
            player.cancel_idle()

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, (commands.MissingRequiredArgument, commands.BadArgument, commands.BadLiteralArgument)):
            await ctx.send(f"Argumen tidak valid. Lihat `{PREFIX}help`.", ephemeral=True)
            return
        if isinstance(error, commands.CheckFailure):
            return  # the check already replied
        log.exception("Command %s failed", ctx.command, exc_info=error)
        await ctx.send("Terjadi kesalahan saat menjalankan perintah.", ephemeral=True)


bot = Stellar()


# ------------------------------------------------------------------ checks

async def _reply(ctx: commands.Context, text: str) -> None:
    await ctx.send(text, ephemeral=True)


def in_voice():
    """User must be in a voice channel (and in Stellar's, if it is connected)."""
    async def predicate(ctx: commands.Context) -> bool:
        if not ctx.guild or not isinstance(ctx.author, discord.Member):
            await _reply(ctx, "Perintah ini hanya bisa dipakai di server.")
            return False
        if not ctx.author.voice or not ctx.author.voice.channel:
            await _reply(ctx, "Masuk ke voice channel terlebih dahulu.")
            return False
        voice = ctx.guild.voice_client
        if voice and voice.channel != ctx.author.voice.channel and bot.get_player(ctx.guild).is_active:
            await _reply(ctx, f"Stellar sedang dipakai di **{voice.channel}**.")
            return False
        return True
    return commands.check(predicate)


def playing():
    async def predicate(ctx: commands.Context) -> bool:
        if not ctx.guild or not bot.get_player(ctx.guild).current:
            await _reply(ctx, "Tidak ada lagu yang sedang diputar.")
            return False
        return True
    return commands.check(predicate)


def parse_time(text: str) -> Optional[int]:
    if not re.fullmatch(r"\d+(:\d{1,2}){0,2}", text.strip()):
        return None
    seconds = 0
    for part in text.strip().split(":"):
        seconds = seconds * 60 + int(part)
    return seconds


# ------------------------------------------------------------------ playback commands

@bot.hybrid_command(name="play", aliases=["p"], description="Putar lagu/playlist YouTube atau cari dengan judul.")
@app_commands.describe(query="Judul lagu, URL YouTube, atau URL playlist")
@in_voice()
async def play(ctx: commands.Context, *, query: str) -> None:
    await ctx.defer()
    await ctx.send(await bot.enqueue(ctx.guild, ctx.author, ctx.channel, query))


@bot.hybrid_command(name="playnext", aliases=["pn"], description="Tambahkan lagu agar diputar setelah lagu ini.")
@app_commands.describe(query="Judul lagu, URL YouTube, atau URL playlist")
@in_voice()
async def playnext(ctx: commands.Context, *, query: str) -> None:
    await ctx.defer()
    await ctx.send(await bot.enqueue(ctx.guild, ctx.author, ctx.channel, query, front=True))


@bot.hybrid_command(name="search", description="Cari 10 hasil YouTube lalu pilih yang mau diputar.")
@app_commands.describe(query="Kata kunci pencarian")
@in_voice()
async def search(ctx: commands.Context, *, query: str) -> None:
    await ctx.defer()
    try:
        tracks = await search_tracks(query, 10)
    except Exception as exc:
        await ctx.send(f"Pencarian gagal.\n-# {str(exc)[:300]}")
        return
    if not tracks:
        await ctx.send("Tidak ada hasil.")
        return
    embed = discord.Embed(title=f"🔎 Hasil untuk “{query[:200]}”", color=0x5865F2, description="\n".join(
        f"`{i}.` {discord.utils.escape_markdown(t.title[:70])} · `{fmt_time(t.duration)}`"
        for i, t in enumerate(tracks, 1)))
    await ctx.send(embed=embed, view=SearchView(tracks))


@bot.hybrid_command(name="join", description="Masuk ke voice channel kamu.")
@in_voice()
async def join(ctx: commands.Context) -> None:
    voice = await bot.connect_to(ctx.author)
    bot.get_player(ctx.guild).text_channel = ctx.channel
    bot.get_player(ctx.guild).schedule_idle()
    await ctx.send(f"✨ Stellar masuk ke **{voice.channel.name}**.")


@bot.hybrid_command(name="pause", description="Jeda pemutaran.")
@in_voice()
@playing()
async def pause(ctx: commands.Context) -> None:
    player = bot.get_player(ctx.guild)
    if player.is_paused:
        await ctx.send("Lagu sudah dijeda. Pakai `resume` untuk melanjutkan.", ephemeral=True)
        return
    player.toggle_pause()
    await bot.refresh_panel(player)
    await ctx.send("⏸️ Dijeda.")


@bot.hybrid_command(name="resume", description="Lanjutkan pemutaran.")
@in_voice()
@playing()
async def resume(ctx: commands.Context) -> None:
    player = bot.get_player(ctx.guild)
    if not player.is_paused:
        await ctx.send("Lagu tidak sedang dijeda.", ephemeral=True)
        return
    player.toggle_pause()
    await bot.refresh_panel(player)
    await ctx.send("▶️ Dilanjutkan.")


@bot.hybrid_command(name="skip", aliases=["s", "next"], description="Lewati lagu saat ini.")
@in_voice()
@playing()
async def skip(ctx: commands.Context) -> None:
    bot.get_player(ctx.guild).skip()
    await ctx.send("⏭️ Lagu dilewati.")


@bot.hybrid_command(name="skipto", description="Lompat ke nomor lagu tertentu di antrean.")
@app_commands.describe(position="Nomor lagu di antrean")
@in_voice()
async def skipto(ctx: commands.Context, position: int) -> None:
    track = bot.get_player(ctx.guild).skip_to(position)
    await ctx.send(f"⏭️ Lompat ke **{discord.utils.escape_markdown(track.title)}**." if track
                   else "Nomor antrean tidak valid.")


@bot.hybrid_command(name="previous", aliases=["prev", "back"], description="Putar lagu sebelumnya.")
@in_voice()
async def previous(ctx: commands.Context) -> None:
    await ctx.defer()
    track = await bot.get_player(ctx.guild).previous()
    await ctx.send(f"⏮️ Memutar ulang **{discord.utils.escape_markdown(track.title)}**." if track
                   else "Belum ada lagu sebelumnya.")


@bot.hybrid_command(name="replay", description="Ulang lagu saat ini dari awal.")
@in_voice()
@playing()
async def replay(ctx: commands.Context) -> None:
    await ctx.defer()
    await bot.get_player(ctx.guild).seek(0)
    await ctx.send("🔄 Diulang dari awal.")


@bot.hybrid_command(name="seek", description="Lompat ke menit tertentu, mis. 1:30 atau 90.")
@app_commands.describe(time="Posisi, format detik atau m:ss")
@in_voice()
@playing()
async def seek(ctx: commands.Context, time: str) -> None:
    seconds = parse_time(time)
    if seconds is None:
        await ctx.send("Format waktu tidak valid. Contoh: `1:30` atau `90`.", ephemeral=True)
        return
    await ctx.defer()
    await bot.get_player(ctx.guild).seek(seconds)
    await ctx.send(f"⏩ Lompat ke `{fmt_time(seconds)}`.")


@bot.hybrid_command(name="forward", aliases=["ff"], description="Maju beberapa detik (default 10).")
@in_voice()
@playing()
async def forward(ctx: commands.Context, seconds: int = 10) -> None:
    await ctx.defer()
    player = bot.get_player(ctx.guild)
    await player.seek(player.position + seconds)
    await ctx.send(f"⏩ +{seconds} detik.")


@bot.hybrid_command(name="rewind", aliases=["rw"], description="Mundur beberapa detik (default 10).")
@in_voice()
@playing()
async def rewind(ctx: commands.Context, seconds: int = 10) -> None:
    await ctx.defer()
    player = bot.get_player(ctx.guild)
    await player.seek(max(0.0, player.position - seconds))
    await ctx.send(f"⏪ -{seconds} detik.")


@bot.hybrid_command(name="stop", description="Hentikan musik dan kosongkan antrean.")
@in_voice()
async def stop(ctx: commands.Context) -> None:
    player = bot.get_player(ctx.guild)
    player.stop()
    await bot.refresh_panel(player, finished=True)
    await ctx.send("⏹️ Musik dihentikan dan antrean dikosongkan.")


@bot.hybrid_command(name="leave", aliases=["dc", "disconnect"], description="Keluar dari voice channel.")
async def leave(ctx: commands.Context) -> None:
    if not ctx.guild or not ctx.guild.voice_client:
        await ctx.send("Stellar tidak sedang berada di voice channel.", ephemeral=True)
        return
    await bot.disconnect_player(ctx.guild)
    await ctx.send("👋 Stellar keluar dari voice channel.")


@bot.hybrid_command(name="volume", aliases=["vol"], description="Atur volume 0–150%.")
@app_commands.describe(percent="Volume dalam persen (0–150)")
@in_voice()
async def volume(ctx: commands.Context, percent: Optional[int] = None) -> None:
    player = bot.get_player(ctx.guild)
    if percent is None:
        await ctx.send(f"🔊 Volume saat ini {round(player.volume * 100)}%.")
        return
    player.set_volume(percent)
    await bot.refresh_panel(player)
    await ctx.send(f"🔊 Volume diatur ke {round(player.volume * 100)}%.")


@bot.hybrid_command(name="loop", description="Ulang lagu ini, seluruh antrean, atau matikan.")
@app_commands.describe(mode="off, track, atau queue (kosongkan untuk berganti mode)")
@in_voice()
async def loop(ctx: commands.Context, mode: Optional[Literal["off", "track", "queue"]] = None) -> None:
    player = bot.get_player(ctx.guild)
    if mode:
        player.loop_mode = LoopMode(mode)
    else:
        player.cycle_loop()
    await bot.refresh_panel(player)
    await ctx.send(f"🔁 Loop: **{LOOP_LABELS[player.loop_mode]}**.")


@bot.hybrid_command(name="autoplay", description="Putar lagu terkait otomatis saat antrean habis.")
@in_voice()
async def autoplay(ctx: commands.Context) -> None:
    player = bot.get_player(ctx.guild)
    player.autoplay = not player.autoplay
    await bot.refresh_panel(player)
    await ctx.send(f"♾️ Autoplay **{'aktif' if player.autoplay else 'mati'}**.")


@bot.hybrid_command(name="filter", description="Efek audio: bassboost, nightcore, vaporwave, 8d, karaoke.")
@app_commands.describe(name="Nama filter")
@in_voice()
@playing()
async def filter_(ctx: commands.Context,
                  name: Literal["off", "bassboost", "nightcore", "vaporwave", "8d", "karaoke"]) -> None:
    await ctx.defer()
    await bot.get_player(ctx.guild).set_filter(name)
    await ctx.send(f"🎚️ Filter: **{FILTER_LABELS[name]}**.")


# ------------------------------------------------------------------ queue commands

@bot.hybrid_command(name="queue", aliases=["q"], description="Lihat antrean lagu.")
async def queue(ctx: commands.Context) -> None:
    if not ctx.guild:
        return
    view = QueueView(bot.get_player(ctx.guild))
    await ctx.send(embed=view.embed(), view=view)


@bot.hybrid_command(name="nowplaying", aliases=["np", "player"], description="Tampilkan media player di bawah chat.")
@playing()
async def nowplaying(ctx: commands.Context) -> None:
    player = bot.get_player(ctx.guild)
    player.text_channel = ctx.channel
    if ctx.interaction:
        await ctx.send("🎛️ Media player dipindahkan ke sini.", ephemeral=True)
    await bot.send_panel(player)


@bot.hybrid_command(name="remove", aliases=["rm"], description="Hapus lagu dari antrean berdasarkan nomor.")
@app_commands.describe(position="Nomor lagu di antrean")
@in_voice()
async def remove(ctx: commands.Context, position: int) -> None:
    player = bot.get_player(ctx.guild)
    if not 1 <= position <= len(player.queue):
        await ctx.send("Nomor antrean tidak valid.", ephemeral=True)
        return
    track = player.queue[position - 1]
    del player.queue[position - 1]
    await bot.refresh_panel(player)
    await ctx.send(f"🗑️ **{discord.utils.escape_markdown(track.title)}** dihapus dari antrean.")


@bot.hybrid_command(name="move", description="Pindahkan posisi lagu di antrean.")
@app_commands.describe(source="Nomor lagu sekarang", target="Nomor tujuan")
@in_voice()
async def move(ctx: commands.Context, source: int, target: int) -> None:
    player = bot.get_player(ctx.guild)
    size = len(player.queue)
    if not (1 <= source <= size and 1 <= target <= size):
        await ctx.send("Nomor antrean tidak valid.", ephemeral=True)
        return
    track = player.queue[source - 1]
    del player.queue[source - 1]
    player.queue.insert(target - 1, track)
    await bot.refresh_panel(player)
    await ctx.send(f"↕️ **{discord.utils.escape_markdown(track.title)}** dipindah ke posisi #{target}.")


@bot.hybrid_command(name="shuffle", description="Acak urutan antrean.")
@in_voice()
async def shuffle(ctx: commands.Context) -> None:
    player = bot.get_player(ctx.guild)
    count = player.shuffle()
    await bot.refresh_panel(player)
    await ctx.send(f"🔀 {count} lagu diacak.")


@bot.hybrid_command(name="clear", description="Kosongkan antrean tanpa menghentikan lagu saat ini.")
@in_voice()
async def clear(ctx: commands.Context) -> None:
    player = bot.get_player(ctx.guild)
    count = len(player.queue)
    player.queue.clear()
    await bot.refresh_panel(player)
    await ctx.send(f"🧹 {count} lagu dihapus dari antrean.")


# ------------------------------------------------------------------ lyrics commands

@bot.hybrid_command(name="lyrics", aliases=["ly", "lirik"], description="Buka panel lirik + romaji (lagu saat ini atau cari judul).")
@app_commands.describe(query="Opsional: judul lagu yang ingin dicari")
async def lyrics(ctx: commands.Context, *, query: Optional[str] = None) -> None:
    if not ctx.guild:
        return
    player = bot.get_player(ctx.guild)
    if not query and not player.current:
        await ctx.send("Putar lagu dulu, atau beri judul: `/lyrics GHOST Hoshimachi Suisei`.", ephemeral=True)
        return
    if ctx.interaction:
        await ctx.send("🎤 Membuka panel lirik…", ephemeral=True)
    await bot.open_lyrics(ctx.channel, player, karaoke=False, query=query)


@bot.hybrid_command(name="karaoke", aliases=["k"], description="Panel karaoke: lirik berjalan mengikuti lagu.")
@playing()
async def karaoke(ctx: commands.Context) -> None:
    if ctx.interaction:
        await ctx.send("🎙️ Membuka panel karaoke…", ephemeral=True)
    await bot.open_lyrics(ctx.channel, bot.get_player(ctx.guild), karaoke=True)


# ------------------------------------------------------------------ help

@bot.hybrid_command(name="help", description="Lihat daftar perintah Stellar.")
async def help_command(ctx: commands.Context) -> None:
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
        "Sumber: LRCLIB, SimpMusic, MusicBrainz (Smart Search)"))
    embed.set_footer(text="Tip: tombol 🎤 di media player membuka karaoke untuk lagu yang sedang diputar.")
    await ctx.send(embed=embed)


if __name__ == "__main__":
    if not TOKEN or TOKEN in ("replace_me", "token_bot_anda_di_sini"):
        raise RuntimeError("DISCORD_TOKEN belum diatur. Salin .env.example menjadi .env lalu isi token.")
    bot.run(TOKEN, log_handler=None)
