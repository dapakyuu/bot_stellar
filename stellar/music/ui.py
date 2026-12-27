"""Media player: the rendered now-playing card, embed and controls."""
from __future__ import annotations

import colorsys
import hashlib
import io
import os
import random
import time
from functools import lru_cache
from typing import TYPE_CHECKING, Optional

import discord
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .. import theme
from ..lyrics.matching import clean_search_title
from .player import FILTER_LABELS, FILTERS, LOOP_LABELS, GuildPlayer, LoopMode, Track, fmt_time

if TYPE_CHECKING:
    from ..bot import Stellar

CARD_W, CARD_H = 1200, 420
COVER = 340

_BOLD_FONTS = [
    os.getenv("CARD_FONT_BOLD", ""),
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "C:/Windows/Fonts/YuGothB.ttc", "C:/Windows/Fonts/meiryob.ttc", "C:/Windows/Fonts/msgothic.ttc",
]
_REGULAR_FONTS = [
    os.getenv("CARD_FONT", ""),
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "C:/Windows/Fonts/YuGothM.ttc", "C:/Windows/Fonts/meiryo.ttc", "C:/Windows/Fonts/msgothic.ttc",
]


@lru_cache(maxsize=32)
def _font(bold: bool, size: int) -> ImageFont.FreeTypeFont:
    for path in _BOLD_FONTS if bold else _REGULAR_FONTS:
        if path and os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default(size)


def _fit(draw: ImageDraw.ImageDraw, text: str, font, width: int, lines: int) -> list[str]:
    """Wrap by character (works for Japanese too) and ellipsize the last line."""
    out, current = [], ""
    for ch in text:
        if draw.textlength(current + ch, font=font) <= width:
            current += ch
            continue
        # Break Latin words at the last space instead of mid-word.
        cut = current.rfind(" ")
        if cut > len(current) * 0.5 and ch.isascii() and ch.isalnum():
            current, carry = current[:cut], current[cut + 1:]
        else:
            carry = ""
        out.append(current.rstrip())
        current = (carry + ch).lstrip()
        if len(out) == lines:
            break
    if len(out) < lines and current:
        out.append(current)
    if len(out) == lines and "".join(out) != text.replace("\n", ""):
        last = out[-1]
        while last and draw.textlength(last + "…", font=font) > width:
            last = last[:-1]
        out[-1] = last.rstrip() + "…"
    return out


def _accent(art: Image.Image) -> tuple[int, int, int]:
    """A vivid version of the cover's dominant colour, readable on dark."""
    small = art.resize((32, 32)).convert("RGB")
    best, best_score = (88, 101, 242), -1.0
    for r, g, b in small.getdata():
        h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        score = s * (1 - abs(l - 0.5) * 1.6)
        if score > best_score:
            best_score, best = score, (h, l, s)
    if best_score <= 0.05:
        return (150, 160, 255)
    h, l, s = best
    r, g, b = colorsys.hls_to_rgb(h, 0.62, max(s, 0.55))
    return int(r * 255), int(g * 255), int(b * 255)


def render_card(art_bytes: Optional[bytes], track: Track) -> tuple[io.BytesIO, int]:
    try:
        art = Image.open(io.BytesIO(art_bytes)).convert("RGB") if art_bytes else None
    except OSError:
        art = None
    if art is None:
        art = Image.new("RGB", (480, 360), (40, 42, 60))
    # Trim the black letterbox bars YouTube thumbnails often carry.
    box = art.convert("L").point(lambda v: 255 if v > 24 else 0).getbbox()
    if box and (box[2] - box[0]) > art.width * 0.5 and (box[3] - box[1]) > art.height * 0.5:
        art = art.crop(box)
    accent = _accent(art)

    bg = ImageOps.fit(art, (CARD_W, CARD_H)).filter(ImageFilter.GaussianBlur(36))
    bg = Image.blend(bg, Image.new("RGB", bg.size, (8, 8, 14)), 0.62)
    shade = Image.linear_gradient("L").rotate(90).resize((CARD_W, CARD_H))
    bg = Image.composite(bg, Image.new("RGB", bg.size, (8, 8, 14)), shade.point(lambda v: 255 - v // 3))
    card = bg.convert("RGBA")

    # Cover with a soft shadow and rounded corners.
    x0 = y0 = (CARD_H - COVER) // 2
    shadow = Image.new("RGBA", card.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((x0 + 6, y0 + 14, x0 + COVER + 6, y0 + COVER + 14), 34,
                                             fill=(0, 0, 0, 170))
    card.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(18)))
    cover = ImageOps.fit(art, (COVER, COVER))
    mask = Image.new("L", (COVER, COVER), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, COVER, COVER), 30, fill=255)
    card.paste(cover, (x0, y0), mask)

    draw = ImageDraw.Draw(card)
    tx, max_w = x0 + COVER + 50, CARD_W - (x0 + COVER + 50) - 50

    chip_font = _font(True, 22)
    chip = "♪  Sedang diputar"
    cw = int(draw.textlength(chip, font=chip_font)) + 36
    draw.rounded_rectangle((tx, 52, tx + cw, 92), 20, fill=accent + (255,))
    draw.text((tx + 18, 72), chip, font=chip_font, fill=(12, 12, 18), anchor="lm")

    title_font = _font(True, 52)
    y = 112
    for line in _fit(draw, clean_search_title(track.title) or track.title, title_font, max_w, 2):
        draw.text((tx, y), line, font=title_font, fill=(248, 248, 252))
        y += 66
    draw.text((tx, y + 6), _fit(draw, track.uploader, _font(False, 32), max_w, 1)[0],
              font=_font(False, 32), fill=accent + (255,))

    # Equalizer bars, seeded per song so each track has its own shape.
    rng = random.Random(hashlib.md5(track.url.encode()).hexdigest())
    base, bars = CARD_H - 52, 44
    step = max_w / bars
    for i in range(bars):
        h = 10 + rng.random() ** 1.6 * 58
        bx = tx + i * step
        alpha = 255 if i < bars * 0.4 else 110
        draw.rounded_rectangle((bx, base - h, bx + step * 0.55, base), 4, fill=accent + (alpha,))
    meta = f"{fmt_time(track.duration)}   ·   diminta {track.requester or '—'}"
    draw.text((tx, base + 14), meta, font=_font(False, 24), fill=(190, 190, 205))

    out = io.BytesIO()
    card.convert("RGB").save(out, "PNG", optimize=True)
    out.seek(0)
    return out, (accent[0] << 16) | (accent[1] << 8) | accent[2]


def progress_bar(position: float, duration: Optional[int], width: int = 16) -> str:
    if not duration:
        return f"`{fmt_time(position)}` 🔴 **LIVE**"
    ratio = min(max(position / duration, 0), 1)
    filled = round(ratio * width)
    bar = "▰" * filled + "▱" * (width - filled)
    return f"`{fmt_time(position)}` {bar} `{fmt_time(duration)}`"


def _short(text: str, limit: int) -> str:
    # Brackets would break the [title](url) links these strings are put in.
    text = discord.utils.escape_markdown(text).replace("[", "(").replace("]", ")")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


# ------------------------------------------------------------------ views

async def _controller(interaction: discord.Interaction) -> Optional[GuildPlayer]:
    """Only listeners in Stellar's voice channel may press the controls."""
    bot: "Stellar" = interaction.client  # type: ignore[assignment]
    guild = interaction.guild
    voice = guild.voice_client if guild else None
    member = interaction.user if isinstance(interaction.user, discord.Member) else None
    if not guild or not voice or not member or not member.voice or member.voice.channel != voice.channel:
        await interaction.response.send_message(
            embed=theme.error("Kontrol ini hanya untuk pendengar.", "Masuk ke voice channel Stellar dulu."),
            ephemeral=True)
        return None
    return bot.get_player(guild)


async def _update_panel(interaction: discord.Interaction, player: GuildPlayer) -> None:
    message = interaction.message
    if message and message.flags.components_v2:
        await interaction.response.edit_message(view=PlayerView(player))
    else:  # an old embed-style panel: refresh the current one instead
        await interaction.response.defer()
        bot: "Stellar" = interaction.client  # type: ignore[assignment]
        await bot.refresh_panel(player)


class _Control(discord.ui.Button):
    """Persistent player button; its handler lives in HANDLERS, keyed by name."""

    def __init__(self, key: str, *, emoji: str, style=discord.ButtonStyle.secondary,
                 label: Optional[str] = None, disabled: bool = False) -> None:
        super().__init__(custom_id=f"stellar:{key}", emoji=emoji, style=style, label=label, disabled=disabled)
        self.key = key

    async def callback(self, interaction: discord.Interaction) -> None:
        await HANDLERS[self.key](interaction)


class _FilterSelect(discord.ui.Select):
    def __init__(self, current: Optional[str] = None) -> None:
        super().__init__(custom_id="stellar:filter", placeholder="🎚️ Filter audio",
                         options=[discord.SelectOption(label=label, value=name, default=name == current)
                                  for name, label in FILTER_LABELS.items()])

    async def callback(self, interaction: discord.Interaction) -> None:
        if not (player := await _controller(interaction)):
            return
        await player.set_filter(self.values[0])
        await _update_panel(interaction, player)


class PlayerView(discord.ui.LayoutView):
    """The now-playing card: one Components V2 container with the controls inside.

    Controls carry fixed custom_ids so they keep working after a restart."""

    def __init__(self, player: Optional[GuildPlayer] = None) -> None:
        super().__init__(timeout=None)
        Style = discord.ButtonStyle
        paused = bool(player and player.is_paused)
        loop = player.loop_mode if player else LoopMode.OFF
        auto = bool(player and player.autoplay)

        transport = discord.ui.ActionRow(
            _Control("prev", emoji="⏮️", disabled=bool(player) and not player.history),
            _Control("toggle", emoji="▶️" if paused else "⏸️", style=Style.success if paused else Style.primary),
            _Control("skip", emoji="⏭️"),
            _Control("loop", emoji="🔂" if loop is LoopMode.TRACK else "🔁",
                     style=Style.secondary if loop is LoopMode.OFF else Style.success),
            _Control("stop", emoji="⏹️", style=Style.danger),
        )
        tools = discord.ui.ActionRow(
            _Control("shuffle", emoji="🔀"),
            _Control("voldown", emoji="🔉"),
            _Control("volup", emoji="🔊"),
            _Control("autoplay", emoji="♾️", style=Style.success if auto else Style.secondary),
            _Control("queue", emoji="📜"),
        )
        actions = discord.ui.ActionRow(
            _Control("lyrics", emoji="🎤", label="Lirik & Karaoke"),
            _Control("add", emoji="➕", label="Tambah lagu"),
            _Control("like", emoji="❤️", label="Favorit"),
        )
        filters = discord.ui.ActionRow(_FilterSelect(player.filter if player else None))

        if not player or not player.current:
            # Registration copy for persistence: controls only.
            self.add_item(discord.ui.Container(transport, tools, actions, filters))
            return

        track = player.current
        requester = f"<@{track.requester_id}>" if track.requester_id else (track.requester or "—")
        state = "⏸️ **Dijeda**" if paused else "▶️ **Memutar**"
        if not paused and track.duration:
            # Discord counts this down live on every client, between panel refreshes.
            speed = FILTERS.get(player.filter, ("", 1.0))[1] or 1.0
            ends = int(time.time() + max(track.duration - player.position, 0) / speed)
            state += f" · selesai <t:{ends}:R>"
        header = (f"### [{_short(track.title, 90)}]({track.url})\n"
                  f"{_short(track.uploader or '—', 60)} · diminta {requester}")
        upcoming = list(player.queue)[:3]
        total = sum(t.duration or 0 for t in player.queue)
        status = " · ".join([
            f"🔊 {round(player.volume * 100)}%",
            f"🔁 {LOOP_LABELS[loop]}",
            f"🎚️ {FILTER_LABELS.get(player.filter, player.filter)}",
            f"♾️ {'Aktif' if auto else 'Mati'}",
        ])

        container = discord.ui.Container(accent_colour=player.accent)
        container.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem("attachment://card.png")))
        container.add_item(discord.ui.TextDisplay(header))
        container.add_item(discord.ui.TextDisplay(f"{state}\n{progress_bar(player.position, track.duration)}"))
        container.add_item(discord.ui.Separator())
        for row in (transport, tools, actions, filters):
            container.add_item(row)
        container.add_item(discord.ui.Separator())
        if upcoming:
            lines = "\n".join(f"`{i}` {_short(t.title, 48)} · `{fmt_time(t.duration)}`"
                              for i, t in enumerate(upcoming, 1))
            more = f" · +{len(player.queue) - 3} lagi" if len(player.queue) > 3 else ""
            container.add_item(discord.ui.TextDisplay(f"**Berikutnya**{more}\n{lines}"))
        container.add_item(discord.ui.TextDisplay(
            f"-# {status} · {len(player.queue)} lagu ({fmt_time(total)})"))
        self.add_item(container)


def finished_view() -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(
        discord.ui.TextDisplay("### ⏹️ Antrean selesai\nPutar lagu lagi dengan `/play <judul>`."),
        discord.ui.TextDisplay("-# Stellar · Music & Karaoke"),
        accent_colour=theme.NEUTRAL))
    return view


# ---------------------------------------------------------------- handlers

async def _h_prev(interaction: discord.Interaction) -> None:
    if not (player := await _controller(interaction)):
        return
    await interaction.response.defer()
    if not await player.previous():
        await interaction.followup.send(embed=theme.warning("Belum ada lagu sebelumnya."), ephemeral=True)


async def _h_toggle(interaction: discord.Interaction) -> None:
    if not (player := await _controller(interaction)):
        return
    if player.toggle_pause() is None:
        await interaction.response.send_message(embed=theme.warning("Tidak ada lagu yang aktif."), ephemeral=True)
        return
    await _update_panel(interaction, player)


async def _h_skip(interaction: discord.Interaction) -> None:
    if not (player := await _controller(interaction)):
        return
    if not player.skip():
        await interaction.response.send_message(embed=theme.warning("Tidak ada lagu yang aktif."), ephemeral=True)
        return
    await interaction.response.defer()


async def _h_stop(interaction: discord.Interaction) -> None:
    if not (player := await _controller(interaction)):
        return
    bot: "Stellar" = interaction.client  # type: ignore[assignment]

    async def do_stop() -> str:
        player.stop()
        await bot.refresh_panel(player, finished=True)
        return "⏹️ Musik dihentikan dan antrean dikosongkan."
    await theme.confirm(interaction, f"Hentikan musik dan hapus **{len(player.queue)} lagu** di antrean?",
                        do_stop, "Ya, hentikan")


def _simple(action):
    async def handler(interaction: discord.Interaction) -> None:
        if not (player := await _controller(interaction)):
            return
        action(player)
        await _update_panel(interaction, player)
    return handler


async def _h_lyrics(interaction: discord.Interaction) -> None:
    if not (player := await _controller(interaction)):
        return
    await interaction.response.defer()
    bot: "Stellar" = interaction.client  # type: ignore[assignment]
    await bot.open_lyrics(interaction.channel, player, karaoke=True)


async def _h_queue(interaction: discord.Interaction) -> None:
    bot: "Stellar" = interaction.client  # type: ignore[assignment]
    if not interaction.guild:
        return
    view = QueueView(bot.get_player(interaction.guild), interaction.user.id)
    view.interaction = interaction
    await interaction.response.send_message(view=view, ephemeral=True)


async def _h_add(interaction: discord.Interaction) -> None:
    if await _controller(interaction):
        await interaction.response.send_modal(AddSongModal())


async def _h_like(interaction: discord.Interaction) -> None:
    """Save the current song to the presser's own "Favorit" playlist."""
    from ..playlists import FAVORITES, PlaylistError
    bot: "Stellar" = interaction.client  # type: ignore[assignment]
    player = bot.players.get(interaction.guild.id) if interaction.guild else None
    track = player.current if player else None
    if not track:
        await interaction.response.send_message(embed=theme.warning("Tidak ada lagu yang sedang diputar."),
                                                ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    title = _short(track.title, 60)
    try:
        _, added = await bot.playlists.add(interaction.user.id, FAVORITES, [track], create=True, unique=True)
    except PlaylistError as exc:
        await interaction.followup.send(embed=theme.error(str(exc), "Hapus beberapa lagu dengan `/playlist remove`."),
                                        ephemeral=True)
        return
    if not added:
        await interaction.followup.send(embed=theme.notice(
            f"❤️ **{title}** sudah ada di playlist **{FAVORITES}**.", hint="Putar dengan `/playlist play Favorit`."),
            ephemeral=True)
        return
    await interaction.followup.send(embed=theme.success(f"❤️ **{title}** disimpan ke playlist **{FAVORITES}**."),
                                    ephemeral=True)


def _toggle_autoplay(player: GuildPlayer) -> None:
    player.autoplay = not player.autoplay


HANDLERS = {
    "prev": _h_prev, "toggle": _h_toggle, "skip": _h_skip, "stop": _h_stop,
    "loop": _simple(lambda p: p.cycle_loop()),
    "shuffle": _simple(lambda p: p.shuffle()),
    "voldown": _simple(lambda p: p.set_volume(round(p.volume * 100) - 10)),
    "volup": _simple(lambda p: p.set_volume(round(p.volume * 100) + 10)),
    "autoplay": _simple(_toggle_autoplay),
    "lyrics": _h_lyrics, "queue": _h_queue, "add": _h_add, "like": _h_like,
}


class AddSongModal(discord.ui.Modal, title="Tambah lagu ke antrean"):
    query = discord.ui.TextInput(label="Judul lagu, atau link YouTube/Spotify",
                                 placeholder="mis. YOASOBI Idol atau https://open.spotify.com/playlist/…",
                                 max_length=300)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot: "Stellar" = interaction.client  # type: ignore[assignment]
        member = interaction.user
        if not interaction.guild or not isinstance(member, discord.Member):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await bot.enqueue(interaction.guild, member, interaction.channel, str(self.query))
        await interaction.followup.send(embed=result, ephemeral=True)


class QueueView(theme.TimeoutLayout):
    PER_PAGE = 10

    def __init__(self, player: GuildPlayer, owner_id: Optional[int] = None) -> None:
        super().__init__(timeout=180, owner_id=owner_id)
        self.player = player
        self.page = 0
        self.build()

    @property
    def pages(self) -> int:
        return max(1, -(-len(self.player.queue) // self.PER_PAGE))

    def build(self) -> None:
        self.clear_items()
        player = self.player
        self.page = min(self.page, self.pages - 1)
        container = discord.ui.Container(accent_colour=player.accent)
        container.add_item(discord.ui.TextDisplay("### 📜 Antrean"))
        if player.current:
            now = (f"**Sedang diputar**\n[{_short(player.current.title, 70)}]({player.current.url})\n"
                   f"-# `{fmt_time(player.position)} / {fmt_time(player.current.duration)}` · "
                   f"{_short(player.current.uploader or '—', 40)}")
            if player.current.thumbnail:
                container.add_item(discord.ui.Section(now, accessory=discord.ui.Thumbnail(player.current.thumbnail)))
            else:
                container.add_item(discord.ui.TextDisplay(now))
        else:
            container.add_item(discord.ui.TextDisplay("Tidak ada lagu yang sedang diputar."))
        container.add_item(discord.ui.Separator())
        start = self.page * self.PER_PAGE
        items = list(player.queue)[start:start + self.PER_PAGE]
        if items:
            container.add_item(discord.ui.TextDisplay("\n".join(
                f"`{i:>2}` {_short(t.title, 45)} · `{fmt_time(t.duration)}`"
                for i, t in enumerate(items, start + 1))))
        else:
            container.add_item(discord.ui.TextDisplay("Antrean kosong.\n-# 💡 Tambah lagu dengan `/play <judul>`."))
        container.add_item(discord.ui.Separator())
        back = discord.ui.Button(emoji="◀️", disabled=self.page == 0)
        indicator = discord.ui.Button(label=f"Hal. {self.page + 1}/{self.pages}", disabled=True)
        forward = discord.ui.Button(emoji="▶️", disabled=self.page >= self.pages - 1)
        back.callback = self._go(-1)
        forward.callback = self._go(1)
        container.add_item(discord.ui.ActionRow(back, indicator, forward))
        total = sum(t.duration or 0 for t in player.queue)
        container.add_item(discord.ui.TextDisplay(
            f"-# {len(player.queue)} lagu · total {fmt_time(total)} · Loop {LOOP_LABELS[player.loop_mode]}"))
        self.add_item(container)

    def _go(self, step: int):
        async def callback(interaction: discord.Interaction) -> None:
            self.page += step
            self.build()
            await interaction.response.edit_message(view=self)
        return callback


class SearchView(theme.TimeoutLayout):
    """Search results card: 5 results per page with cover thumbnails, a numbered
    button per result, and page navigation, all inside one container."""

    PER_PAGE = 5

    def __init__(self, tracks: list[Track], query: str, owner_id: Optional[int] = None) -> None:
        super().__init__(timeout=120, owner_id=owner_id)
        self.tracks = tracks
        self.query = query
        self.page = 0
        self.build()

    @property
    def pages(self) -> int:
        return max(1, -(-len(self.tracks) // self.PER_PAGE))

    def build(self) -> None:
        self.clear_items()
        container = discord.ui.Container(accent_colour=theme.BRAND)
        container.add_item(discord.ui.TextDisplay(
            f"### 🔎 Hasil pencarian\n-# “{_short(self.query, 80)}” · {len(self.tracks)} hasil"))
        container.add_item(discord.ui.Separator())
        start = self.page * self.PER_PAGE
        picks = []
        for n, track in enumerate(self.tracks[start:start + self.PER_PAGE], start + 1):
            text = (f"**`{n}`** [{_short(track.title, 70)}]({track.url})\n"
                    f"-# {_short(track.uploader or '—', 40)} · `{fmt_time(track.duration)}`")
            if track.thumbnail:
                container.add_item(discord.ui.Section(text, accessory=discord.ui.Thumbnail(track.thumbnail)))
            else:
                container.add_item(discord.ui.TextDisplay(text))
            button = discord.ui.Button(label=f"Putar {n}", style=discord.ButtonStyle.primary)
            button.callback = self._play(n - 1)
            picks.append(button)
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.ActionRow(*picks))
        back = discord.ui.Button(emoji="◀️", disabled=self.page == 0)
        indicator = discord.ui.Button(label=f"Hal. {self.page + 1}/{self.pages}", disabled=True)
        forward = discord.ui.Button(emoji="▶️", disabled=self.page >= self.pages - 1)
        back.callback = self._go(-1)
        forward.callback = self._go(1)
        container.add_item(discord.ui.ActionRow(back, indicator, forward))
        container.add_item(discord.ui.TextDisplay("-# Tekan Putar sesuai nomor lagu · hilang setelah 2 menit"))
        self.add_item(container)

    def _go(self, step: int):
        async def callback(interaction: discord.Interaction) -> None:
            self.page += step
            self.build()
            await interaction.response.edit_message(view=self)
        return callback

    async def on_timeout(self) -> None:
        # Expired results are just clutter: remove the message.
        try:
            if self.message:
                await self.message.delete()
            elif self.interaction:
                await self.interaction.delete_original_response()
        except discord.HTTPException:
            pass

    def _play(self, index: int):
        async def callback(interaction: discord.Interaction) -> None:
            bot: "Stellar" = interaction.client  # type: ignore[assignment]
            member = interaction.user
            if not interaction.guild or not isinstance(member, discord.Member):
                return
            await interaction.response.defer()
            self.stop()
            track = self.tracks[index]
            result = await bot.enqueue(interaction.guild, member, interaction.channel, track.url)
            done = discord.ui.LayoutView(timeout=None)
            text = result.description or ""
            text = f"{text}\n-# dari pencarian “{_short(self.query, 80)}”"
            done.add_item(discord.ui.Container(discord.ui.TextDisplay(text),
                                               accent_colour=result.colour.value if result.colour else theme.BRAND))
            await interaction.edit_original_response(view=done)
        return callback
