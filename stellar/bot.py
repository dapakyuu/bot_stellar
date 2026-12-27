"""Stellar core: the bot class shared by every cog.

Holds per-guild players, the media player panel, the lyrics panels and the
voice connection. Commands live in stellar/cogs and are loaded in setup_hook.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional
from urllib.parse import urlparse

import aiohttp
import discord
from discord.ext import commands, tasks

from . import theme
from .config import ALONE_TIMEOUT, GUILD_ID, PREFIX
from .http import ServiceError
from .lyrics.client import LyricsClient
from .lyrics.ui import LyricsPanel
from .manga.mangadex import MangaError
from .music import spotify
from .music.player import MAX_QUEUE, GuildPlayer, Track, extract_tracks, fmt_time
from .music.ui import PlayerView, finished_view, render_card
from .playlists import PlaylistStore

log = logging.getLogger("stellar")

COGS = ("stellar.cogs.playback", "stellar.cogs.queue", "stellar.cogs.playlists", "stellar.cogs.lyrics",
        "stellar.cogs.manga", "stellar.cogs.anime", "stellar.cogs.general")
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}


def is_allowed_query(query: str) -> bool:
    """Plain text becomes a YouTube search; URLs must point to YouTube or Spotify."""
    query = query.strip()
    if not re.match(r"^[a-z][a-z0-9+.-]*://", query, re.I):
        # block yt-dlp prefixes and the internal "match:" marker
        return not query.lower().startswith(("ytsearch", "file:", "match:"))
    return (urlparse(query).hostname or "").lower() in YOUTUBE_HOSTS or spotify.is_spotify(query)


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
        self.playlists = PlaylistStore()
        self._connect_locks: dict[int, asyncio.Lock] = {}
        self._reconnecting: set[int] = set()

    # ---------------------------------------------------------- setup
    async def setup_hook(self) -> None:
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        self.lyrics = LyricsClient(self.session)
        self.add_view(PlayerView())  # persistent buttons survive restarts
        for cog in COGS:
            await self.load_extension(cog)
        if GUILD_ID:
            guild = discord.Object(id=int(GUILD_ID))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            log.info("Synced slash commands to development guild %s", GUILD_ID)
        else:
            await self.tree.sync()
            log.info("Synced global slash commands")
        self.panel_updater.start()

    async def close(self) -> None:
        for panel in list(self.lyrics_panels.values()):
            await panel.close()
        if self.session:
            await self.session.close()
        self.playlists.close()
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
            await player.text_channel.send(embed=theme.warning(
                f"Tidak dapat memutar **{discord.utils.escape_markdown(track.title)}**, lanjut ke lagu berikutnya.",
                reason))

    async def on_idle_leave(self, player: GuildPlayer) -> None:
        if player.text_channel:
            await player.text_channel.send(embed=theme.notice(
                "💤 Stellar keluar karena tidak ada aktivitas.", theme.NEUTRAL, hint="Panggil lagi dengan `/play <judul>`."))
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
                view=PlayerView(player), file=file)
        except discord.HTTPException as exc:
            log.warning("Could not send player panel: %s", exc)
            return
        lyrics = self.lyrics_panels.get(player.guild.id)
        if lyrics and getattr(lyrics.channel, "id", None) == player.text_channel.id:
            await lyrics.repost()

    async def refresh_panel(self, player: GuildPlayer, finished: bool = False) -> None:
        message = player.panel_message
        if not message:
            return
        try:
            if finished or not player.current:
                await message.edit(view=finished_view(), attachments=[])
                player.panel_message = None
            else:
                await message.edit(view=PlayerView(player))
        except discord.NotFound:
            player.panel_message = None
        except discord.HTTPException as exc:
            log.info("Panel refresh failed: %s", exc)

    @tasks.loop(seconds=10)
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
            if voice and not voice.is_connected():
                # Left over from a network drop: replace it, but keep the player and queue.
                self._reconnecting.add(member.guild.id)
                try:
                    await voice.disconnect(force=True)
                    voice = await channel.connect(self_deaf=True)
                finally:
                    self._reconnecting.discard(member.guild.id)
                return voice  # type: ignore[return-value]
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

    async def load_tracks(self, query: str, limit: int, member: discord.abc.User
                          ) -> tuple[Optional[str], list[Track]]:
        """YouTube URL, playlist or search, or a Spotify track/album/playlist link.
        Raises SpotifyError or a yt-dlp error."""
        name = getattr(member, "display_name", member.name)
        if spotify.is_spotify(query):
            assert self.session
            return await spotify.fetch_tracks(self.session, query, limit, name, member.id)
        return await extract_tracks(query, limit, name, member.id)

    async def enqueue(self, guild: discord.Guild, member: discord.Member, channel, query: str,
                      front: bool = False) -> discord.Embed:
        """Shared by /play, /playnext, the search menu and the Add song button."""
        if not is_allowed_query(query):
            return theme.error("Link itu tidak didukung.",
                               "Pakai link YouTube atau Spotify (lagu, album, playlist), atau ketik judul lagunya.")
        return await self._enqueue(guild, member, channel, front,
                                   lambda space: self.load_tracks(query.strip(), space, member), query)

    async def enqueue_tracks(self, guild: discord.Guild, member: discord.Member, channel, tracks: list[Track],
                             label: str, front: bool = False) -> discord.Embed:
        """Queue tracks that are already known, e.g. from a saved playlist."""
        async def load(space: int) -> tuple[Optional[str], list[Track]]:
            return label, tracks[:space]
        return await self._enqueue(guild, member, channel, front, load, label)

    async def _enqueue(self, guild: discord.Guild, member: discord.Member, channel, front: bool,
                       load, query: str) -> discord.Embed:
        if not await self.connect_to(member):
            return theme.error("Stellar tidak bisa masuk ke voice channel kamu.",
                               "Masuk ke voice channel dulu. Kalau Stellar sedang dipakai di channel lain, gabung ke sana.")
        player = self.get_player(guild)
        player.text_channel = channel
        space = MAX_QUEUE - len(player.queue)
        if space <= 0:
            return theme.warning(f"Antrean penuh (maksimum {MAX_QUEUE} lagu).", "Hapus beberapa lagu dengan `/remove` atau `/clear`.")
        try:
            playlist, tracks = await load(space)
        except spotify.SpotifyError as exc:
            return theme.error(str(exc), "Pastikan link Spotify-nya publik, lalu coba lagi.")
        except Exception as exc:
            log.info("Extraction failed for %r: %s", query, exc)
            return theme.error("YouTube tidak dapat memproses permintaan itu.",
                               "Coba judul atau link lain. Video privat dan berbatas usia tidak bisa diputar.")
        if not tracks:
            return theme.warning("Tidak ada lagu yang ditemukan.", "Coba kata kunci lain, misalnya judul + nama artis.")
        if front:
            player.queue.extendleft(reversed(tracks))
        else:
            player.queue.extend(tracks)
        asyncio.create_task(player.play_next())
        name = discord.utils.escape_markdown(tracks[0].title)
        if playlist or len(tracks) > 1:
            label = discord.utils.escape_markdown(playlist or "playlist")
            note = f" (dibatasi {space} karena antrean maksimum {MAX_QUEUE})" if len(tracks) == space else ""
            return theme.success(f"**{len(tracks)} lagu** dari *{label}* ditambahkan ke antrean{note}.")
        where = "diputar berikutnya" if front else f"posisi #{len(player.queue)}" if player.current else "diputar"
        return theme.success(f"**{name}** · `{fmt_time(tracks[0].duration)}` · {where}")

    # ---------------------------------------------------------- events
    async def on_ready(self) -> None:
        log.info("Stellar online as %s (%s)", self.user, self.user.id if self.user else "?")
        await self.change_presence(activity=discord.Activity(type=discord.ActivityType.listening,
                                                             name=f"/play · {PREFIX}help"))

    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState,
                                    after: discord.VoiceState) -> None:
        guild = member.guild
        if self.user and member.id == self.user.id:
            if (before.channel and not after.channel and guild.id in self.players
                    and guild.id not in self._reconnecting):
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
        cause = getattr(error, "original", error)
        if isinstance(cause, (ServiceError, MangaError)):
            await ctx.send(embed=theme.error(str(cause)), ephemeral=True)
            return
        name = ctx.command.qualified_name if ctx.command else ""
        hint = f"Lihat cara pakainya: `{PREFIX}help{' ' + name if name else ''}`"
        if isinstance(error, commands.MissingRequiredArgument):
            await ctx.send(embed=theme.error(f"Bagian **{error.param.name}** belum diisi.", hint), ephemeral=True)
            return
        if isinstance(error, commands.BadLiteralArgument):
            choices = ", ".join(f"`{c}`" for c in error.literals)
            await ctx.send(embed=theme.error(f"Pilihan **{error.param.name}** tidak dikenal.", f"Gunakan salah satu: {choices}"),
                           ephemeral=True)
            return
        if isinstance(error, commands.BadArgument):
            await ctx.send(embed=theme.error("Isian perintahnya tidak sesuai format.", hint), ephemeral=True)
            return
        if isinstance(error, commands.NoPrivateMessage):
            await ctx.send(embed=theme.error("Perintah ini hanya bisa dipakai di server."), ephemeral=True)
            return
        if isinstance(error, commands.CheckFailure):
            return  # the check already replied
        log.exception("Command %s failed", ctx.command, exc_info=error)
        await ctx.send(embed=theme.error("Ada yang tidak beres saat menjalankan perintah ini.",
                                         "Coba lagi sebentar lagi. Kalau terus terjadi, laporkan ke admin server."),
                       ephemeral=True)


