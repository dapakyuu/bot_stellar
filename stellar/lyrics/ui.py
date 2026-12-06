"""Lyrics & karaoke panel: the Discord version of the extension's side panel.

Features mirrored from the extension: Smart Search, manual search, SimpMusic
lookup by YouTube video ID, a result picker (with SYNC marks), synced
karaoke that follows playback, a karaoke on/off toggle, timing offset in
0.5 s steps, romaji under Japanese lines, plain and instrumental results,
and an automatic new search when the song changes.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Optional

import discord
from discord.utils import escape_markdown

from ..music.player import GuildPlayer, fmt_time
from .client import SOURCES, LyricsClient
from .matching import best_index, guess_queries
from .models import LyricLine, LyricResult, LyricsError, parse_lrc, romanize

if TYPE_CHECKING:
    from ..bot import Stellar

log = logging.getLogger("stellar.lyrics.ui")

OFFSET_STEP = 0.5
PAGE_CHARS = 3600
EDIT_INTERVAL = 0.9


def format_offset(value: float) -> str:
    value = round(value * 10) / 10
    return f"+{value:.1f}s" if value > 0 else f"{value:.1f}s" if value < 0 else "0.0s"


def _esc(text: str) -> str:
    return escape_markdown(text) if text.strip() else "♪"


class LyricsPanel:
    def __init__(self, bot: "Stellar", player: GuildPlayer, channel: discord.abc.Messageable,
                 karaoke: bool = True) -> None:
        self.bot = bot
        self.player = player
        self.channel = channel
        self.client: LyricsClient = bot.lyrics
        self.results: list[LyricResult] = []
        self.index = 0
        self.lines: list[LyricLine] = []            # synced lines
        self.plain: list[tuple[str, str]] = []       # (text, romaji)
        self.pages: list[str] = []
        self.page = 0
        self.offset = 0.0
        self.karaoke = karaoke
        self._want_karaoke = karaoke  # mode chosen when the panel was opened
        self.follow = True          # re-search automatically when the song changes
        self.source = "all"         # source picker; "all" = every source
        self.last_query: Optional[str] = None  # last manual search text
        self.track_key: Optional[str] = None
        self.status = "🔎 Mencari lirik…"
        self.message: Optional[discord.Message] = None
        self.closed = False
        self._task: Optional[asyncio.Task] = None
        self._last_active = -2
        self._last_edit = 0.0
        self._render_lock = asyncio.Lock()
        self._view: Optional["LyricsView"] = None

    def new_view(self) -> "LyricsView":
        # Stop the previous view so edits every second don't pile up in memory.
        if self._view:
            self._view.stop()
        self._view = LyricsView(self)
        return self._view

    # ---------------------------------------------------------- lifecycle
    async def start(self, query: Optional[str] = None) -> None:
        self.message = await self.channel.send(embed=self.embed(), view=self.new_view())
        if query:
            self.follow = False
            await self.manual_search(query)
        else:
            await self.smart_search_current()
        await self.render(force=True)
        self._task = asyncio.create_task(self._loop())

    async def close(self, delete: bool = False) -> None:
        self.closed = True
        if self._task:
            self._task.cancel()
        if self._view:
            self._view.stop()
        if self.message:
            try:
                if delete:
                    await self.message.delete()
                else:
                    await self.message.edit(view=None)
            except discord.HTTPException:
                pass

    async def _loop(self) -> None:
        try:
            while not self.closed:
                await asyncio.sleep(0.35)
                current = self.player.current
                key = current.url if current else None
                if self.follow and key and key != self.track_key:
                    await self.smart_search_current()
                    await self.render(force=True)
                    continue
                if self.live:
                    active = self.active_index()
                    if active != self._last_active and time.monotonic() - self._last_edit >= EDIT_INTERVAL:
                        await self.render()
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("Lyrics panel loop crashed")
            if not self.closed:
                self._task = asyncio.create_task(self._loop())  # keep the panel alive

    # ---------------------------------------------------------- searching
    async def smart_search_current(self) -> None:
        track = self.player.current
        if not track:
            self.status = "Tidak ada lagu yang diputar. Pakai 🔎 Cari untuk mencari manual."
            self._set_results([])
            return
        self.track_key = track.url
        self.source, self.last_query = "all", None
        self.status = f"🔎 Smart Search (semua sumber): {track.title}"
        await self.render(force=True)
        try:
            results = await self.client.smart_search(track.title, track.uploader, track.duration,
                                                     track.video_id, track.song, track.artist,
                                                     track.captions)
        except LyricsError as exc:
            results, self.status = [], f"Pencarian gagal: {exc}"
        self._set_results(results, best_index(results, track.duration))
        self.karaoke = self._want_karaoke
        if not results:
            self.status = f"Lirik tidak ditemukan untuk \"{track.title}\"."

    async def manual_search(self, query: str) -> None:
        self.last_query = query
        self.status = f"🔎 Mencari di {SOURCES[self.source]}: {query}"
        await self.render(force=True)
        track = self.player.current
        duration = track.duration if track else None
        try:
            # The playing video's subtitles only make sense for the playing song.
            caps = track.captions if track and self.source == "captions" else None
            results = await self.client.search(query, duration, self.source, track_captions=caps)
        except LyricsError as exc:
            results, self.status = [], f"Pencarian gagal: {exc}"
        self._set_results(results, best_index(results, duration))
        if not results:
            self.status = f"Lirik tidak ditemukan di {SOURCES[self.source]} untuk \"{query}\"."

    async def simpmusic_current(self) -> None:
        track = self.player.current
        if not track or not track.video_id:
            self.status = "Video ID YouTube tidak ditemukan."
            return
        self.status = f"🔎 Mencari melalui SimpMusic: {track.video_id}"
        await self.render(force=True)
        try:
            item = await self.client.simpmusic_video(track.video_id)
        except LyricsError as exc:
            item, self.status = None, f"SimpMusic gagal: {exc}"
        if item:
            if not item.track_name:
                item.track_name = track.title
            self._set_results([item])
        elif not self.status.startswith("SimpMusic gagal"):
            self.status = "SimpMusic tidak menemukan lirik."

    def _set_results(self, results: list[LyricResult], index: int = 0) -> None:
        self.results = results
        self.select(index if results else -1)

    def select(self, index: int) -> None:
        self.index = index
        self.lines, self.plain, self.page, self._last_active = [], [], 0, -2
        item = self.result
        if not item:
            self.pages = []
            return
        if item.has_synced:
            self.lines = [LyricLine(l.time, l.text, romanize(l.text)) for l in parse_lrc(item.synced)]
            self.karaoke = True  # every new synced lyric starts with karaoke on
        text = item.plain or "\n".join(l.text for l in self.lines)
        self.plain = [(line, romanize(line)) for line in text.splitlines()]
        self.pages = self._paginate()
        self.status = f"{len(self.results)} hasil"

    def _paginate(self) -> list[str]:
        pages, current = [], ""
        for text, roma in self.plain:
            block = _esc(text) if text.strip() else ""
            if roma:
                block += f"\n-# {escape_markdown(roma)}"
            if len(current) + len(block) + 1 > PAGE_CHARS and current:
                pages.append(current)
                current = block
            else:
                current += ("\n" if current else "") + block
        if current:
            pages.append(current)
        return pages or ["*(kosong)*"]

    # ---------------------------------------------------------- state
    @property
    def result(self) -> Optional[LyricResult]:
        return self.results[self.index] if 0 <= self.index < len(self.results) else None

    @property
    def has_synced(self) -> bool:
        return bool(self.lines)

    @property
    def live(self) -> bool:
        return self.karaoke and self.has_synced and self.player.current is not None

    def active_index(self) -> int:
        # Small lead hides Discord's edit latency.
        effective = self.player.position - self.offset + 0.4
        active = -1
        for i, line in enumerate(self.lines):
            if line.time <= effective:
                active = i
            else:
                break
        return active

    # ---------------------------------------------------------- rendering
    def embed(self) -> discord.Embed:
        item = self.result
        color = self.player.accent
        if not item:
            return discord.Embed(title="🎤 Lirik Stellar", description=self.status, color=color)
        embed = discord.Embed(title=f"🎤 {item.track_name} — {item.artist_name or '?'}"[:256], color=color)
        if item.instrumental:
            embed.description = "## 🎼 Instrumental\nLagu ini tidak memiliki lirik."
        elif self.live:
            embed.description = self._karaoke_text()
        else:
            self.page = min(self.page, len(self.pages) - 1)
            embed.description = self.pages[self.page] if self.pages else "Hasil ini tidak memiliki lirik."
        kind = "SYNC" if self.has_synced else "Instrumental" if item.instrumental else "Plain"
        parts = [item.source, kind, f"Offset {format_offset(self.offset)}",
                 f"Hasil {self.index + 1}/{len(self.results)}"]
        if not self.live and len(self.pages) > 1:
            parts.append(f"Hal. {self.page + 1}/{len(self.pages)}")
        if item.album_name:
            parts.append(item.album_name)
        embed.set_footer(text=" · ".join(parts)[:2048])
        return embed

    def _karaoke_text(self) -> str:
        active = self.active_index()
        position = self.player.position
        duration = self.player.current.duration if self.player.current else None
        out = [f"-# ⏱ {fmt_time(position)} / {fmt_time(duration)}" + (" · ⏸ dijeda" if self.player.is_paused else "")]
        for j in range(max(0, active - 2), active):
            out.append(f"-# {_esc(self.lines[j].text)}")
        if active >= 0:
            line = self.lines[active]
            out.append(f"## {_esc(line.text)}")
            if line.romaji:
                out.append(f"**{escape_markdown(line.romaji)}**")
        else:
            out.append("## ♪ …")
        for j in range(active + 1, min(active + 5, len(self.lines))):
            out.append(_esc(self.lines[j].text))
            if j == active + 1 and self.lines[j].romaji:
                out.append(f"-# {escape_markdown(self.lines[j].romaji)}")
        return "\n".join(out)[:4096]

    async def render(self, force: bool = False) -> None:
        if not self.message or self.closed:
            return
        async with self._render_lock:
            if self.live:
                self._last_active = self.active_index()
            try:
                await self.message.edit(embed=self.embed(), view=self.new_view())
                self._last_edit = time.monotonic()
            except discord.NotFound:
                await self.bot.drop_lyrics_panel(self)
            except discord.HTTPException as exc:
                log.info("Lyrics panel edit failed: %s", exc)


class LyricsView(discord.ui.View):
    def __init__(self, panel: LyricsPanel) -> None:
        super().__init__(timeout=None)
        self.panel = panel
        self.add_item(SourceSelect(panel))
        if panel.results:
            self.add_item(ResultSelect(panel))
        self.karaoke_toggle.disabled = not panel.has_synced
        self.karaoke_toggle.label = "Karaoke: ON" if panel.karaoke else "Karaoke: OFF"
        self.karaoke_toggle.style = (discord.ButtonStyle.success if panel.karaoke and panel.has_synced
                                     else discord.ButtonStyle.secondary)
        self.minus.disabled = self.plus.disabled = not panel.has_synced
        self.offset_label.label = format_offset(panel.offset)
        paging = not panel.live and len(panel.pages) > 1
        self.prev_page.disabled = not paging or panel.page == 0
        self.next_page.disabled = not paging or panel.page >= len(panel.pages) - 1
        self.follow.style = discord.ButtonStyle.success if panel.follow else discord.ButtonStyle.secondary

    async def _update(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(embed=self.panel.embed(), view=self.panel.new_view())
        self.panel._last_edit = time.monotonic()

    @discord.ui.button(label="Karaoke: ON", emoji="🎙️", row=2)
    async def karaoke_toggle(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.panel.karaoke = not self.panel.karaoke
        await self._update(interaction)

    @discord.ui.button(label="-0.5s", style=discord.ButtonStyle.secondary, row=2)
    async def minus(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.panel.offset -= OFFSET_STEP
        await self._update(interaction)

    @discord.ui.button(label="0.0s", style=discord.ButtonStyle.secondary, row=2)
    async def offset_label(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.panel.offset = 0.0  # tap the label to reset
        await self._update(interaction)

    @discord.ui.button(label="+0.5s", style=discord.ButtonStyle.secondary, row=2)
    async def plus(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.panel.offset += OFFSET_STEP
        await self._update(interaction)

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.secondary, row=3)
    async def prev_page(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.panel.page = max(0, self.panel.page - 1)
        await self._update(interaction)

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.secondary, row=3)
    async def next_page(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.panel.page += 1
        await self._update(interaction)

    @discord.ui.button(label="Cari", emoji="🔎", style=discord.ButtonStyle.primary, row=3)
    async def search(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(LyricsSearchModal(self.panel))

    @discord.ui.button(label="Smart", emoji="✨", style=discord.ButtonStyle.primary, row=3)
    async def smart(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer()
        self.panel.follow = True
        await self.panel.smart_search_current()
        await self.panel.render(force=True)

    @discord.ui.button(label="SimpMusic ID", emoji="🆔", style=discord.ButtonStyle.secondary, row=3)
    async def simpmusic(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer()
        await self.panel.simpmusic_current()
        await self.panel.render(force=True)

    @discord.ui.button(label="Ikuti lagu", emoji="🔗", row=4)
    async def follow(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.panel.follow = not self.panel.follow
        await self._update(interaction)

    @discord.ui.button(label="Tutup", emoji="✖️", style=discord.ButtonStyle.danger, row=4)
    async def close(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer()
        await self.panel.bot.drop_lyrics_panel(self.panel, delete=True)


class ResultSelect(discord.ui.Select):
    def __init__(self, panel: LyricsPanel) -> None:
        self.panel = panel
        options = []
        for i, item in enumerate(panel.results[:25]):
            detail = item.artist_name or "?"
            if item.album_name:
                detail += f" [{item.album_name}]"
            tags = " · ".join(t for t in ("SYNC" if item.has_synced else "", item.source,
                                          fmt_time(item.duration) if item.duration else "",
                                          f"cocok {round(item.score)}%") if t)
            label = ("⭐ " if item.primary else "") + (item.track_name or "Unknown")
            options.append(discord.SelectOption(label=label[:100], value=str(i),
                                                description=f"{detail} · {tags}"[:100],
                                                default=i == panel.index))
        super().__init__(placeholder="Pilih hasil lirik…", options=options, row=1)

    async def callback(self, interaction: discord.Interaction) -> None:
        self.panel.select(int(self.values[0]))
        await interaction.response.edit_message(embed=self.panel.embed(), view=self.panel.new_view())


class SourceSelect(discord.ui.Select):
    """Single choice, like radio buttons: which source fills the result dropdown."""

    def __init__(self, panel: LyricsPanel) -> None:
        self.panel = panel
        options = [discord.SelectOption(label=f"Sumber: {label}"[:100], value=key, default=key == panel.source)
                   for key, label in SOURCES.items()]
        super().__init__(placeholder="Sumber lirik", options=options, row=0)

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        panel = self.panel
        panel.source = self.values[0]
        track = panel.player.current
        if panel.source == "all" and not panel.last_query and track:
            await panel.smart_search_current()
        else:
            guesses = guess_queries(track.title, track.uploader, track.song, track.artist) if track else []
            query = panel.last_query or (guesses[0].text if guesses else "")
            if not query:
                panel.status = "Ketik judul dulu lewat 🔎 Cari."
            else:
                panel.follow = False
                await panel.manual_search(query)
        await panel.render(force=True)


class LyricsSearchModal(discord.ui.Modal, title="Cari lirik"):
    query = discord.ui.TextInput(label="Judul lagu (opsional + penyanyi)", max_length=200,
                                 placeholder="mis. GHOST Hoshimachi Suisei")

    def __init__(self, panel: LyricsPanel) -> None:
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        self.panel.follow = False
        await self.panel.manual_search(str(self.query))
        await self.panel.render(force=True)
