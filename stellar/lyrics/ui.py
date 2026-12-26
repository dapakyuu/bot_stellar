"""Lyrics & karaoke panel: the Discord version of the extension's side panel.

Features mirrored from the extension: Smart Search, manual search, a result picker (with SYNC marks), synced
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
PAGE_CHARS = 2200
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
        self.message = await self.channel.send(view=self.new_view())
        if query:
            await self.manual_search(query)
        else:
            await self.smart_search_current()
        await self.render(force=True)
        self._task = asyncio.create_task(self._loop())

    async def repost(self) -> None:
        """Move the panel to the bottom of the chat, right under a new player."""
        if self.closed or not self.message:
            return
        async with self._render_lock:
            old = self.message
            try:
                self.message = await self.channel.send(view=self.new_view())
                self._last_edit = time.monotonic()
            except discord.HTTPException as exc:
                log.info("Lyrics panel repost failed: %s", exc)
                return
            try:
                await old.delete()
            except discord.HTTPException:
                pass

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
                    ended = discord.ui.LayoutView(timeout=None)
                    ended.add_item(discord.ui.Container(
                        discord.ui.TextDisplay("### 🎤 Panel lirik ditutup\n-# Buka lagi dengan `/lyrics` atau `/karaoke`."),
                        accent_colour=0x2B2D31))
                    await self.message.edit(view=ended)
            except discord.HTTPException:
                pass

    async def _loop(self) -> None:
        try:
            while not self.closed:
                await asyncio.sleep(0.35)
                current = self.player.current
                key = current.url if current else None
                if self.follow and key and key != self.track_key:
                    self.offset = 0.0  # each song needs its own timing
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
        # Clear the old song's lyrics so the panel shows the search is running.
        self.status = f"### 🔎 Mencari lirik…\n{_esc(track.title)}\n-# Smart Search di semua sumber"
        self._set_results([])
        await self.render(force=True)
        try:
            results = await self.client.smart_search(track.title, track.uploader, track.duration,
                                                     track.video_id, track.song, track.artist,
                                                     track.captions)
        except LyricsError as exc:
            results, self.status = [], f"Pencarian gagal: {exc}"
        self._set_results(results, best_index(results, track.duration))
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

    def _set_results(self, results: list[LyricResult], index: int = 0) -> None:
        # Synced lyrics first; sort is stable, so ranking within each group is kept.
        chosen = results[index] if 0 <= index < len(results) else None
        results = sorted(results, key=lambda r: not r.has_synced)
        index = results.index(chosen) if chosen in results else 0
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
    def body(self) -> str:
        item = self.result
        if not item:
            return self.status
        if item.instrumental:
            return "## 🎼 Instrumental\nLagu ini tidak memiliki lirik."
        if self.live:
            return self._karaoke_text()
        self.page = min(self.page, len(self.pages) - 1)
        return self.pages[self.page] if self.pages else "Hasil ini tidak memiliki lirik."

    def _karaoke_text(self) -> str:
        active = self.active_index()
        position = self.player.position
        duration = self.player.current.duration if self.player.current else None
        out = [f"-# ⏱ {fmt_time(position)} / {fmt_time(duration)}" + (" · ⏸ dijeda" if self.player.is_paused else "")]
        for j in range(max(0, active - 2), active):
            out.append(f"-# {_esc(self.lines[j].text)}")
        if active >= 0:
            line = self.lines[active]
            # The sung line: quote bar + heading so it stands out.
            out.append(f"> ## {_esc(line.text)}")
            if line.romaji:
                out.append(f"> **{escape_markdown(line.romaji)}**")
        else:
            out.append("> ## ♪ …")
        for j in range(active + 1, min(active + 5, len(self.lines))):
            if j == active + 1:
                # Next line: bold, with its romaji, so singers can get ready.
                out.append(f"**{_esc(self.lines[j].text)}**")
                if self.lines[j].romaji:
                    out.append(f"*{escape_markdown(self.lines[j].romaji)}*")
            else:
                out.append(_esc(self.lines[j].text))
        return "\n".join(out)[:2400]

    async def render(self, force: bool = False) -> None:
        if not self.message or self.closed:
            return
        async with self._render_lock:
            if self.live:
                self._last_active = self.active_index()
            try:
                await self.message.edit(view=self.new_view())
                self._last_edit = time.monotonic()
            except discord.NotFound:
                await self.bot.drop_lyrics_panel(self)
            except discord.HTTPException as exc:
                log.info("Lyrics panel edit failed: %s", exc)


class LyricsView(discord.ui.LayoutView):
    """The lyrics card: header, lyrics and every control inside one container."""

    def __init__(self, panel: LyricsPanel) -> None:
        super().__init__(timeout=None)
        self.panel = panel
        Style = discord.ButtonStyle
        item = panel.result
        container = discord.ui.Container(accent_colour=panel.player.accent)

        if item:
            kind = "SYNC" if panel.has_synced else "Instrumental" if item.instrumental else "Plain"
            meta = [item.artist_name or "?", item.source, kind]
            if item.album_name:
                meta.append(item.album_name)
            link = f" · [Buka sumber](<{item.url}>)" if item.url else ""
            container.add_item(discord.ui.TextDisplay(
                f"### 🎤 {_esc(item.track_name or 'Tanpa judul')[:120]}\n-# "
                + " · ".join(_esc(m) for m in meta)[:200] + link))
        else:
            container.add_item(discord.ui.TextDisplay("### 🎤 Lirik Stellar"))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(panel.body()))
        container.add_item(discord.ui.Separator())

        container.add_item(discord.ui.ActionRow(SourceSelect(panel)))
        if panel.results:
            container.add_item(discord.ui.ActionRow(ResultSelect(panel)))

        synced = panel.has_synced
        on = panel.karaoke and synced
        container.add_item(discord.ui.ActionRow(
            self._button("Karaoke", "🎙️", Style.success if on else Style.secondary, self.karaoke_toggle,
                         disabled=not synced),
            self._button("−0.5s", None, Style.secondary, self.minus, disabled=not synced),
            self._button(format_offset(panel.offset), "⏱️", Style.secondary, self.reset_offset, disabled=not synced),
            self._button("+0.5s", None, Style.secondary, self.plus, disabled=not synced),
        ))
        container.add_item(discord.ui.ActionRow(
            self._button("Cari", "🔎", Style.primary, self.search),
            self._button("Smart", "✨", Style.secondary, self.smart),
            self._button("Ikuti", "🔗", Style.success if panel.follow else Style.secondary, self.follow),
        ))
        paging = not panel.live and len(panel.pages) > 1
        pages = f"Hal. {panel.page + 1}/{len(panel.pages)}" if paging else "Hal. 1/1"
        container.add_item(discord.ui.ActionRow(
            self._button(None, "◀️", Style.secondary, self.prev_page, disabled=not paging or panel.page == 0),
            self._button(pages, None, Style.secondary, None, disabled=True),
            self._button(None, "▶️", Style.secondary, self.next_page,
                         disabled=not paging or panel.page >= len(panel.pages) - 1),
            self._button("Tutup", "✖️", Style.danger, self.close),
        ))
        footer = [f"Offset {format_offset(panel.offset)}"]
        if panel.results:
            footer.append(f"Hasil {panel.index + 1}/{len(panel.results)}")
        footer.append("Ikuti lagu: " + ("aktif" if panel.follow else "mati"))
        container.add_item(discord.ui.TextDisplay("-# " + " · ".join(footer)))
        self.add_item(container)

    @staticmethod
    def _button(label, emoji, style, callback, disabled: bool = False) -> discord.ui.Button:
        button = discord.ui.Button(label=label, emoji=emoji, style=style, disabled=disabled)
        if callback:
            button.callback = callback
        return button

    async def _update(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(view=self.panel.new_view())
        self.panel._last_edit = time.monotonic()

    async def karaoke_toggle(self, interaction: discord.Interaction) -> None:
        self.panel.karaoke = not self.panel.karaoke
        await self._update(interaction)

    async def minus(self, interaction: discord.Interaction) -> None:
        self.panel.offset -= OFFSET_STEP
        await self._update(interaction)

    async def reset_offset(self, interaction: discord.Interaction) -> None:
        self.panel.offset = 0.0  # tap the offset to reset it
        await self._update(interaction)

    async def plus(self, interaction: discord.Interaction) -> None:
        self.panel.offset += OFFSET_STEP
        await self._update(interaction)

    async def prev_page(self, interaction: discord.Interaction) -> None:
        self.panel.page = max(0, self.panel.page - 1)
        await self._update(interaction)

    async def next_page(self, interaction: discord.Interaction) -> None:
        self.panel.page += 1
        await self._update(interaction)

    async def search(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(LyricsSearchModal(self.panel))

    async def smart(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        self.panel.follow = True
        await self.panel.smart_search_current()
        await self.panel.render(force=True)

    async def follow(self, interaction: discord.Interaction) -> None:
        self.panel.follow = not self.panel.follow
        await self._update(interaction)

    async def close(self, interaction: discord.Interaction) -> None:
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
            options.append(discord.SelectOption(label=label[:60], value=str(i),
                                                description=f"{detail} · {tags}"[:50],
                                                default=i == panel.index))
        super().__init__(placeholder="📄 Pilih hasil lirik", options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        self.panel.select(int(self.values[0]))
        await interaction.response.edit_message(view=self.panel.new_view())


class SourceSelect(discord.ui.Select):
    """Single choice, like radio buttons: which source fills the result dropdown."""

    def __init__(self, panel: LyricsPanel) -> None:
        self.panel = panel
        options = [discord.SelectOption(label=f"Sumber: {label}"[:100], value=key, default=key == panel.source)
                   for key, label in SOURCES.items()]
        super().__init__(placeholder="🌐 Sumber lirik", options=options)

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
