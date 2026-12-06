"""Media player: the rendered now-playing card, embed and controls."""
from __future__ import annotations

import colorsys
import hashlib
import io
import os
import random
from functools import lru_cache
from typing import TYPE_CHECKING, Optional

import discord
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from ..lyrics.matching import clean_search_title
from .player import FILTER_LABELS, LOOP_LABELS, GuildPlayer, LoopMode, Track, fmt_time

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


def progress_bar(position: float, duration: Optional[int], width: int = 20) -> str:
    if not duration:
        return f"`{fmt_time(position)}` 🔴 **LIVE**"
    ratio = min(max(position / duration, 0), 1)
    filled = round(ratio * width)
    bar = "━" * filled + "●" + "─" * (width - filled)
    return f"`{fmt_time(position)}` {bar} `{fmt_time(duration)}`"


def player_embed(player: GuildPlayer) -> discord.Embed:
    track = player.current
    if not track:
        embed = discord.Embed(title="Antrean selesai", color=0x2B2D31,
                              description="Putar lagu lagi dengan `/play` atau tombol **Tambah lagu**.")
        embed.set_footer(text="Stellar · Music & Karaoke")
        return embed
    state = "⏸️ Dijeda" if player.is_paused else "▶️ Memutar"
    embed = discord.Embed(color=player.accent, title=track.title[:256], url=track.url,
                          description=f"{state}\n{progress_bar(player.position, track.duration)}")
    embed.set_author(name="Stellar Player")
    embed.add_field(name="Channel", value=track.uploader[:1024] or "—")
    embed.add_field(name="Diminta oleh", value=f"<@{track.requester_id}>" if track.requester_id else track.requester or "—")
    embed.add_field(name="Volume", value=f"{round(player.volume * 100)}%")
    embed.add_field(name="Loop", value=LOOP_LABELS[player.loop_mode])
    embed.add_field(name="Filter", value=FILTER_LABELS.get(player.filter, player.filter))
    embed.add_field(name="Autoplay", value="Aktif" if player.autoplay else "Mati")
    upcoming = list(player.queue)[:3]
    if upcoming:
        embed.add_field(name="Berikutnya", inline=False,
                        value="\n".join(f"`{i}.` {t.title[:70]} · `{fmt_time(t.duration)}`"
                                        for i, t in enumerate(upcoming, 1)))
    total = sum(t.duration or 0 for t in player.queue)
    embed.set_footer(text=f"{len(player.queue)} lagu di antrean · total {fmt_time(total)}")
    embed.set_image(url="attachment://card.png")
    return embed


# ------------------------------------------------------------------ views

async def _controller(interaction: discord.Interaction) -> Optional[GuildPlayer]:
    """Only listeners in Stellar's voice channel may press the controls."""
    bot: "Stellar" = interaction.client  # type: ignore[assignment]
    guild = interaction.guild
    voice = guild.voice_client if guild else None
    member = interaction.user if isinstance(interaction.user, discord.Member) else None
    if not guild or not voice or not member or not member.voice or member.voice.channel != voice.channel:
        await interaction.response.send_message("Masuk ke voice channel Stellar dulu untuk memakai kontrol ini.",
                                                ephemeral=True)
        return None
    return bot.get_player(guild)


class PlayerView(discord.ui.View):
    """Persistent controls (custom_id based) so buttons work after a restart."""

    def __init__(self, player: Optional[GuildPlayer] = None) -> None:
        super().__init__(timeout=None)
        if not player:
            return
        self.toggle.emoji = "▶️" if player.is_paused else "⏸️"
        self.toggle.style = discord.ButtonStyle.success if player.is_paused else discord.ButtonStyle.primary
        self.previous.disabled = not player.history
        self.loop.emoji = "🔂" if player.loop_mode is LoopMode.TRACK else "🔁"
        self.loop.style = (discord.ButtonStyle.secondary if player.loop_mode is LoopMode.OFF
                           else discord.ButtonStyle.success)
        self.autoplay.style = discord.ButtonStyle.success if player.autoplay else discord.ButtonStyle.secondary

    async def _refresh(self, interaction: discord.Interaction, player: GuildPlayer) -> None:
        await interaction.response.edit_message(embed=player_embed(player), view=PlayerView(player))

    @discord.ui.button(emoji="⏮️", style=discord.ButtonStyle.secondary, custom_id="stellar:prev", row=0)
    async def previous(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not (player := await _controller(interaction)):
            return
        await interaction.response.defer()
        if not await player.previous():
            await interaction.followup.send("Belum ada lagu sebelumnya.", ephemeral=True)

    @discord.ui.button(emoji="⏸️", style=discord.ButtonStyle.primary, custom_id="stellar:toggle", row=0)
    async def toggle(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not (player := await _controller(interaction)):
            return
        if player.toggle_pause() is None:
            await interaction.response.send_message("Tidak ada lagu aktif.", ephemeral=True)
            return
        await self._refresh(interaction, player)

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.secondary, custom_id="stellar:skip", row=0)
    async def skip(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not (player := await _controller(interaction)):
            return
        if not player.skip():
            await interaction.response.send_message("Tidak ada lagu aktif.", ephemeral=True)
            return
        await interaction.response.defer()

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, custom_id="stellar:stop", row=0)
    async def stop_button(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not (player := await _controller(interaction)):
            return
        player.stop()
        await interaction.response.edit_message(embed=player_embed(player), view=None, attachments=[])

    @discord.ui.button(emoji="🔀", style=discord.ButtonStyle.secondary, custom_id="stellar:shuffle", row=1)
    async def shuffle(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not (player := await _controller(interaction)):
            return
        player.shuffle()
        await self._refresh(interaction, player)

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.secondary, custom_id="stellar:loop", row=1)
    async def loop(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not (player := await _controller(interaction)):
            return
        player.cycle_loop()
        await self._refresh(interaction, player)

    @discord.ui.button(emoji="🔉", style=discord.ButtonStyle.secondary, custom_id="stellar:voldown", row=1)
    async def volume_down(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not (player := await _controller(interaction)):
            return
        player.set_volume(round(player.volume * 100) - 10)
        await self._refresh(interaction, player)

    @discord.ui.button(emoji="🔊", style=discord.ButtonStyle.secondary, custom_id="stellar:volup", row=1)
    async def volume_up(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not (player := await _controller(interaction)):
            return
        player.set_volume(round(player.volume * 100) + 10)
        await self._refresh(interaction, player)

    @discord.ui.button(emoji="♾️", style=discord.ButtonStyle.secondary, custom_id="stellar:autoplay", row=1)
    async def autoplay(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not (player := await _controller(interaction)):
            return
        player.autoplay = not player.autoplay
        await self._refresh(interaction, player)

    @discord.ui.button(label="Lirik & Karaoke", emoji="🎤", style=discord.ButtonStyle.success,
                       custom_id="stellar:lyrics", row=2)
    async def lyrics(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not (player := await _controller(interaction)):
            return
        await interaction.response.defer()
        bot: "Stellar" = interaction.client  # type: ignore[assignment]
        await bot.open_lyrics(interaction.channel, player, karaoke=True)

    @discord.ui.button(label="Antrean", emoji="📜", style=discord.ButtonStyle.secondary,
                       custom_id="stellar:queue", row=2)
    async def queue(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        bot: "Stellar" = interaction.client  # type: ignore[assignment]
        if not interaction.guild:
            return
        view = QueueView(bot.get_player(interaction.guild))
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)

    @discord.ui.button(label="Tambah lagu", emoji="➕", style=discord.ButtonStyle.secondary,
                       custom_id="stellar:add", row=2)
    async def add(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if await _controller(interaction):
            await interaction.response.send_modal(AddSongModal())

    @discord.ui.select(placeholder="🎚️ Filter audio…", custom_id="stellar:filter", row=3,
                       options=[discord.SelectOption(label=label, value=name) for name, label in FILTER_LABELS.items()])
    async def filter_select(self, interaction: discord.Interaction, select: discord.ui.Select) -> None:
        if not (player := await _controller(interaction)):
            return
        await interaction.response.defer()
        await player.set_filter(select.values[0])


class AddSongModal(discord.ui.Modal, title="Tambah lagu ke antrean"):
    query = discord.ui.TextInput(label="Judul lagu, URL YouTube, atau playlist",
                                 placeholder="mis. YOASOBI Idol atau https://youtube.com/playlist?list=…",
                                 max_length=300)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot: "Stellar" = interaction.client  # type: ignore[assignment]
        member = interaction.user
        if not interaction.guild or not isinstance(member, discord.Member):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        message = await bot.enqueue(interaction.guild, member, interaction.channel, str(self.query))
        await interaction.followup.send(message, ephemeral=True)


class QueueView(discord.ui.View):
    PER_PAGE = 10

    def __init__(self, player: GuildPlayer) -> None:
        super().__init__(timeout=180)
        self.player = player
        self.page = 0
        self._sync()

    @property
    def pages(self) -> int:
        return max(1, -(-len(self.player.queue) // self.PER_PAGE))

    def _sync(self) -> None:
        self.page = min(self.page, self.pages - 1)
        self.back.disabled = self.page == 0
        self.forward.disabled = self.page >= self.pages - 1

    def embed(self) -> discord.Embed:
        player = self.player
        embed = discord.Embed(title="📜 Antrean Stellar", color=player.accent)
        if player.current:
            embed.description = (f"**Sedang diputar**\n[{player.current.title}]({player.current.url}) · "
                                 f"`{fmt_time(player.position)} / {fmt_time(player.current.duration)}`\n\n")
        else:
            embed.description = "Tidak ada lagu yang diputar.\n\n"
        start = self.page * self.PER_PAGE
        items = list(player.queue)[start:start + self.PER_PAGE]
        if items:
            embed.description += "\n".join(
                f"`{i}.` {t.title[:60]} · `{fmt_time(t.duration)}` · {t.requester or '—'}"
                for i, t in enumerate(items, start + 1))
        else:
            embed.description += "Antrean kosong."
        total = sum(t.duration or 0 for t in player.queue)
        embed.set_footer(text=f"Halaman {self.page + 1}/{self.pages} · {len(player.queue)} lagu · {fmt_time(total)}"
                              f" · Loop: {LOOP_LABELS[player.loop_mode]}")
        return embed

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.secondary)
    async def back(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.page -= 1
        self._sync()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.secondary)
    async def forward(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.page += 1
        self._sync()
        await interaction.response.edit_message(embed=self.embed(), view=self)


class SearchSelect(discord.ui.Select):
    def __init__(self, tracks: list[Track]) -> None:
        self.tracks = tracks
        super().__init__(placeholder="Pilih lagu untuk diputar…", options=[
            discord.SelectOption(label=t.title[:100], value=str(i),
                                 description=f"{t.uploader} · {fmt_time(t.duration)}"[:100])
            for i, t in enumerate(tracks)])

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: "Stellar" = interaction.client  # type: ignore[assignment]
        member = interaction.user
        if not interaction.guild or not isinstance(member, discord.Member):
            return
        await interaction.response.defer()
        track = self.tracks[int(self.values[0])]
        message = await bot.enqueue(interaction.guild, member, interaction.channel, track.url)
        await interaction.edit_original_response(content=message, embed=None, view=None)


class SearchView(discord.ui.View):
    def __init__(self, tracks: list[Track]) -> None:
        super().__init__(timeout=120)
        self.add_item(SearchSelect(tracks))
