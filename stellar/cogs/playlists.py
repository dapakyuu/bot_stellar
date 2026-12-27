"""Playlist tersimpan. Every command works as /playlist <sub> and st.playlist <sub> (alias st.pl)."""
from __future__ import annotations

import logging
import random
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

from .. import theme
from ..checks import in_voice
from ..music.player import PENDING, Track, fmt_time
from ..music.spotify import SpotifyError
from ..playlists import FAVORITES, MAX_PLAYLISTS, MAX_TRACKS, Playlist, PlaylistError

if TYPE_CHECKING:
    from ..bot import Stellar

log = logging.getLogger("stellar.playlists")


def _short(text: str, limit: int) -> str:
    text = discord.utils.escape_markdown(text).replace("[", "(").replace("]", ")")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _line(n: int, track: dict) -> str:
    title = _short(track.get("title") or "?", 50)
    url = track.get("url") or ""
    if url.startswith("http"):
        title = f"[{title}]({url})"
    return f"`{n:>2}` {title} · `{fmt_time(track.get('duration'))}`"


async def _play(bot: "Stellar", guild: discord.Guild, member: discord.Member, channel,
                playlist: Playlist, shuffle: bool) -> discord.Embed:
    if not playlist.tracks:
        return theme.warning(f"Playlist **{_short(playlist.name, 50)}** masih kosong.",
                             "Tambah lagu dengan `/playlist add`.")
    tracks = [Track.from_dict(t, member.display_name, member.id) for t in playlist.tracks]
    if shuffle:
        random.shuffle(tracks)
    return await bot.enqueue_tracks(guild, member, channel, tracks, playlist.name)


class PlaylistView(theme.TimeoutLayout):
    """One playlist: 10 songs per page, with Play and Shuffle buttons."""

    PER_PAGE = 10

    def __init__(self, bot: "Stellar", playlist: Playlist, owner_id: int) -> None:
        super().__init__(timeout=180, owner_id=owner_id)
        self.bot = bot
        self.playlist = playlist
        self.page = 0
        self.build()

    @property
    def pages(self) -> int:
        return max(1, -(-len(self.playlist.tracks) // self.PER_PAGE))

    def build(self) -> None:
        self.clear_items()
        pl = self.playlist
        container = discord.ui.Container(accent_colour=theme.BRAND)
        container.add_item(discord.ui.TextDisplay(
            f"### 💾 {_short(pl.name, 60)}\n-# {len(pl.tracks)} lagu · total {fmt_time(pl.duration)}"))
        container.add_item(discord.ui.Separator())
        start = self.page * self.PER_PAGE
        items = pl.tracks[start:start + self.PER_PAGE]
        if items:
            container.add_item(discord.ui.TextDisplay("\n".join(
                _line(n, t) for n, t in enumerate(items, start + 1))))
        else:
            container.add_item(discord.ui.TextDisplay(
                "Playlist ini masih kosong.\n-# 💡 Tambah lagu dengan `/playlist add`."))
        container.add_item(discord.ui.Separator())
        play = discord.ui.Button(label="Putar", emoji="▶️", style=discord.ButtonStyle.primary, disabled=not items)
        mixed = discord.ui.Button(label="Acak", emoji="🔀", disabled=not items)
        play.callback, mixed.callback = self._play(False), self._play(True)
        container.add_item(discord.ui.ActionRow(play, mixed))
        if self.pages > 1:
            back = discord.ui.Button(emoji="◀️", disabled=self.page == 0)
            indicator = discord.ui.Button(label=f"Hal. {self.page + 1}/{self.pages}", disabled=True)
            forward = discord.ui.Button(emoji="▶️", disabled=self.page >= self.pages - 1)
            back.callback, forward.callback = self._go(-1), self._go(1)
            container.add_item(discord.ui.ActionRow(back, indicator, forward))
        container.add_item(discord.ui.TextDisplay("-# Hapus lagu: `/playlist remove <nama> <nomor>`"))
        self.add_item(container)

    def _go(self, step: int):
        async def callback(interaction: discord.Interaction) -> None:
            self.page += step
            self.build()
            await interaction.response.edit_message(view=self)
        return callback

    def _play(self, shuffle: bool):
        async def callback(interaction: discord.Interaction) -> None:
            member = interaction.user
            if not interaction.guild or not isinstance(member, discord.Member):
                return
            await interaction.response.defer()
            result = await _play(self.bot, interaction.guild, member, interaction.channel, self.playlist, shuffle)
            await interaction.followup.send(embed=result)
        return callback


class Playlists(commands.Cog):
    def __init__(self, bot: "Stellar") -> None:
        self.bot = bot

    async def _names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        playlists = await self.bot.playlists.list(interaction.user.id)
        current = current.lower()
        return [app_commands.Choice(name=f"{p.name} · {len(p.tracks)} lagu"[:100], value=p.name)
                for p in playlists if current in p.name.lower()][:25]

    async def _load(self, ctx: commands.Context, query: str, limit: int) -> Optional[list[Track]]:
        """Songs for a playlist from a link or search; replies and returns None on failure."""
        from ..bot import is_allowed_query
        if not is_allowed_query(query):
            await ctx.send(embed=theme.error("Link itu tidak didukung.",
                                             "Pakai link YouTube atau Spotify, atau ketik judul lagunya."),
                           ephemeral=True)
            return None
        try:
            _, tracks = await self.bot.load_tracks(query.strip(), limit, ctx.author)
        except SpotifyError as exc:
            await ctx.send(embed=theme.error(str(exc), "Pastikan link Spotify-nya publik."), ephemeral=True)
            return None
        except Exception:
            log.info("Could not load %r for a playlist", query, exc_info=True)
            await ctx.send(embed=theme.error("Lagu dari link itu tidak bisa dimuat.",
                                             "Coba link atau judul lain. Video privat tidak bisa disimpan."),
                           ephemeral=True)
            return None
        if not tracks:
            await ctx.send(embed=theme.warning("Tidak ada lagu yang ditemukan.", "Coba kata kunci atau link lain."),
                           ephemeral=True)
            return None
        return tracks

    # ---------------------------------------------------------- commands
    @commands.hybrid_group(name="playlist", aliases=["pl"], fallback="list", invoke_without_command=True,
                           description="Lihat playlist tersimpanmu.")
    async def playlist(self, ctx: commands.Context) -> None:
        playlists = await self.bot.playlists.list(ctx.author.id)
        container = discord.ui.Container(accent_colour=theme.BRAND)
        container.add_item(discord.ui.TextDisplay(
            f"### 💾 Playlist kamu\n-# {len(playlists)}/{MAX_PLAYLISTS} playlist · bisa diputar di server mana pun"))
        container.add_item(discord.ui.Separator())
        if playlists:
            container.add_item(discord.ui.TextDisplay("\n".join(
                f"• **{_short(p.name, 50)}** · {len(p.tracks)} lagu · `{fmt_time(p.duration)}`" for p in playlists)))
            hint = "Putar: `/playlist play <nama>` · lihat isi: `/playlist show <nama>`"
        else:
            container.add_item(discord.ui.TextDisplay("Kamu belum punya playlist."))
            hint = ("Buat dari link: `/playlist create <nama> <link>` · "
                    "simpan antrean: `/playlist save <nama>` · tekan ❤️ di player untuk Favorit")
        container.add_item(discord.ui.TextDisplay(f"-# 💡 {hint}"))
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(container)
        await ctx.send(view=view, ephemeral=True)

    @playlist.command(name="play", description="Putar playlist tersimpan.")
    @app_commands.describe(name="Nama playlist", acak="Acak urutan lagu")
    @in_voice()
    async def pl_play(self, ctx: commands.Context, name: str, acak: bool = False) -> None:
        await ctx.defer()
        try:
            playlist = await self.bot.playlists.require(ctx.author.id, name)
        except PlaylistError as exc:
            await ctx.send(embed=theme.error(str(exc), "Lihat daftarnya dengan `/playlist`."), ephemeral=True)
            return
        await ctx.send(embed=await _play(self.bot, ctx.guild, ctx.author, ctx.channel, playlist, acak))

    @playlist.command(name="show", description="Lihat isi playlist.")
    @app_commands.describe(name="Nama playlist")
    async def pl_show(self, ctx: commands.Context, *, name: str) -> None:
        try:
            playlist = await self.bot.playlists.require(ctx.author.id, name)
        except PlaylistError as exc:
            await ctx.send(embed=theme.error(str(exc), "Lihat daftarnya dengan `/playlist`."), ephemeral=True)
            return
        view = PlaylistView(self.bot, playlist, ctx.author.id)
        message = await ctx.send(view=view, ephemeral=True)
        if ctx.interaction:
            view.interaction = ctx.interaction
        else:
            view.message = message

    @playlist.command(name="create", description="Buat playlist baru, kosong atau dari link YouTube/Spotify.")
    @app_commands.describe(name="Nama playlist", link="Opsional: link playlist/album/lagu YouTube atau Spotify")
    async def pl_create(self, ctx: commands.Context, name: str, *, link: Optional[str] = None) -> None:
        await ctx.defer(ephemeral=True)
        tracks: list[Track] = []
        if link and not link.strip().lower().startswith(("http://", "https://")):
            await ctx.send(embed=theme.error("Bagian link harus berupa URL YouTube atau Spotify.",
                                             f'Nama berspasi ditulis dalam tanda kutip, mis. `st.pl create "{name} {link}"`.'),
                           ephemeral=True)
            return
        if link:
            loaded = await self._load(ctx, link, MAX_TRACKS)
            if loaded is None:
                return
            tracks = loaded
        try:
            playlist = await self.bot.playlists.create(ctx.author.id, name, tracks)
        except PlaylistError as exc:
            await ctx.send(embed=theme.error(str(exc), "Pakai nama lain atau hapus yang lama dengan `/playlist delete`."),
                           ephemeral=True)
            return
        await ctx.send(embed=theme.success(
            f"💾 Playlist **{_short(playlist.name, 50)}** dibuat dengan {len(playlist.tracks)} lagu."), ephemeral=True)

    @playlist.command(name="save", description="Simpan lagu sekarang + seluruh antrean sebagai playlist baru.")
    @app_commands.describe(name="Nama playlist baru")
    async def pl_save(self, ctx: commands.Context, *, name: str) -> None:
        player = self.bot.players.get(ctx.guild.id) if ctx.guild else None
        tracks = ([player.current] if player and player.current else []) + list(player.queue if player else [])
        if not tracks:
            await ctx.send(embed=theme.warning("Antrean kosong, tidak ada yang bisa disimpan.",
                                               "Putar lagu dulu dengan `/play <judul>`."), ephemeral=True)
            return
        try:
            playlist = await self.bot.playlists.create(ctx.author.id, name, tracks)
        except PlaylistError as exc:
            await ctx.send(embed=theme.error(str(exc), "Pakai nama lain, atau tambahkan lagu dengan `/playlist add`."),
                           ephemeral=True)
            return
        cut = f" (dibatasi {MAX_TRACKS})" if len(tracks) > MAX_TRACKS else ""
        await ctx.send(embed=theme.success(
            f"💾 Antrean disimpan sebagai **{_short(playlist.name, 50)}** · {len(playlist.tracks)} lagu{cut}."),
            ephemeral=True)

    @playlist.command(name="add", description="Tambah lagu ke playlist (kosongkan lagu = lagu yang sedang diputar).")
    @app_commands.describe(name="Nama playlist (dibuat otomatis kalau belum ada)",
                           query="Opsional: judul, link lagu, atau link playlist YouTube/Spotify")
    async def pl_add(self, ctx: commands.Context, name: str, *, query: Optional[str] = None) -> None:
        await ctx.defer(ephemeral=True)
        if query and not ctx.interaction:
            # `st.pl add Malam Minggu` splits a spaced name: catch it before guessing.
            joined = f"{name} {query}".lower()
            spaced = [p.name for p in await self.bot.playlists.list(ctx.author.id)
                      if " " in p.name and joined.startswith(p.name.lower())]
            if spaced:
                await ctx.send(embed=theme.warning(
                    f"Maksudnya playlist **{_short(spaced[0], 50)}**?",
                    f'Nama berspasi ditulis dalam tanda kutip, mis. `st.pl add "{spaced[0]}" judul lagu`.'),
                    ephemeral=True)
                return
        if query:
            tracks = await self._load(ctx, query, MAX_TRACKS)
            if tracks is None:
                return
        else:
            player = self.bot.players.get(ctx.guild.id) if ctx.guild else None
            if not player or not player.current:
                await ctx.send(embed=theme.warning("Tidak ada lagu yang sedang diputar.",
                                                   "Isi bagian lagu, mis. `/playlist add Favorit yoasobi idol`."),
                               ephemeral=True)
                return
            tracks = [player.current]
        try:
            playlist, added = await self.bot.playlists.add(ctx.author.id, name, tracks, create=True)
        except PlaylistError as exc:
            await ctx.send(embed=theme.error(str(exc), "Hapus beberapa lagu dengan `/playlist remove`."), ephemeral=True)
            return
        what = f"**{_short(tracks[0].title, 60)}**" if added == 1 else f"**{added} lagu**"
        cut = f" ({len(tracks) - added} tidak muat)" if added < len(tracks) else ""
        await ctx.send(embed=theme.success(
            f"💾 {what} ditambahkan ke **{_short(playlist.name, 50)}**{cut}."), ephemeral=True)

    @playlist.command(name="remove", description="Hapus satu lagu dari playlist berdasarkan nomor.")
    @app_commands.describe(name="Nama playlist", position="Nomor lagu (lihat /playlist show)")
    async def pl_remove(self, ctx: commands.Context, name: str, position: int) -> None:
        try:
            removed = await self.bot.playlists.remove(ctx.author.id, name, position)
        except PlaylistError as exc:
            await ctx.send(embed=theme.error(str(exc), "Cek nomornya dengan `/playlist show`."), ephemeral=True)
            return
        await ctx.send(embed=theme.success(
            f"🗑️ **{_short(removed.get('title') or '?', 60)}** dihapus dari playlist."), ephemeral=True)

    @playlist.command(name="rename", description="Ganti nama playlist.")
    @app_commands.describe(name="Nama sekarang", new_name="Nama baru")
    async def pl_rename(self, ctx: commands.Context, name: str, *, new_name: str) -> None:
        try:
            playlist = await self.bot.playlists.rename(ctx.author.id, name, new_name)
        except PlaylistError as exc:
            await ctx.send(embed=theme.error(str(exc), "Lihat daftarnya dengan `/playlist`."), ephemeral=True)
            return
        await ctx.send(embed=theme.success(f"✏️ Nama playlist diganti jadi **{_short(playlist.name, 50)}**."),
                       ephemeral=True)

    @playlist.command(name="delete", description="Hapus playlist tersimpan.")
    @app_commands.describe(name="Nama playlist")
    async def pl_delete(self, ctx: commands.Context, *, name: str) -> None:
        playlist = await self.bot.playlists.get(ctx.author.id, name)
        if not playlist:
            await ctx.send(embed=theme.error(f"Playlist **{_short(name, 50)}** tidak ditemukan.",
                                             "Lihat daftarnya dengan `/playlist`."), ephemeral=True)
            return

        async def do_delete() -> str:
            await self.bot.playlists.delete(ctx.author.id, playlist.name)
            return f"🗑️ Playlist **{_short(playlist.name, 50)}** dihapus."
        await theme.confirm(ctx, f"Hapus playlist **{_short(playlist.name, 50)}** ({len(playlist.tracks)} lagu)?",
                            do_delete, "Ya, hapus")

    for _cmd in (pl_play, pl_show, pl_add, pl_remove, pl_rename, pl_delete):
        _cmd.autocomplete("name")(_names)
    del _cmd


async def setup(bot: "Stellar") -> None:
    await bot.add_cog(Playlists(bot))
