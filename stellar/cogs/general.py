"""Bantuan. Every command works as /name and st.name."""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

from ..config import PREFIX

if TYPE_CHECKING:
    from ..bot import Stellar


ACCENT = 0x8B5CF6

# (name, arguments, what it does, example arguments)
CATEGORIES = {
    "play": ("🎵", "Putar Musik", "Mulai memutar dan menambah lagu", [
        ("play", "<judul / URL / playlist>", "Putar lagu atau playlist YouTube. Kalau sudah ada yang diputar, "
         "lagu masuk ke antrean.", "yoasobi idol"),
        ("playnext", "<judul / URL>", "Sisipkan lagu tepat setelah lagu yang sedang diputar.", "lemon kenshi yonezu"),
        ("search", "<kata kunci>", "Tampilkan 10 hasil YouTube, lalu pilih dari menu.", "lofi hip hop"),
        ("join", "", "Panggil bot ke voice channel kamu.", ""),
        ("leave", "", "Keluarkan bot dari voice channel.", ""),
        ("nowplaying", "", "Kirim ulang media player ke bawah chat.", ""),
    ]),
    "control": ("🎛️", "Kontrol", "Atur lagu yang sedang diputar", [
        ("pause", "", "Jeda lagu.", ""),
        ("resume", "", "Lanjutkan lagu yang dijeda.", ""),
        ("skip", "", "Lewati ke lagu berikutnya.", ""),
        ("skipto", "<nomor>", "Lompat ke lagu nomor tertentu di antrean.", "3"),
        ("previous", "", "Putar lagi lagu sebelumnya.", ""),
        ("replay", "", "Ulang lagu ini dari awal.", ""),
        ("seek", "<waktu>", "Lompat ke menit tertentu (1:30 atau 90).", "1:30"),
        ("forward", "[detik]", "Maju beberapa detik, default 10.", "30"),
        ("rewind", "[detik]", "Mundur beberapa detik, default 10.", "15"),
        ("stop", "", "Hentikan musik dan kosongkan antrean.", ""),
    ]),
    "sound": ("🎚️", "Suara & Mode", "Volume, pengulangan, dan efek", [
        ("volume", "<0-150>", "Atur volume dalam persen.", "80"),
        ("loop", "[off / track / queue]", "Ulang lagu ini, seluruh antrean, atau matikan.", "queue"),
        ("autoplay", "", "Nyalakan/matikan lagu terkait otomatis saat antrean habis.", ""),
        ("filter", "<bassboost / nightcore / vaporwave / 8d / karaoke / off>",
         "Pasang efek audio. `karaoke` meredam suara vokal.", "nightcore"),
    ]),
    "queue": ("📜", "Antrean", "Kelola daftar lagu berikutnya", [
        ("queue", "", "Lihat antrean, lengkap dengan halaman.", ""),
        ("remove", "<nomor>", "Hapus satu lagu dari antrean.", "2"),
        ("move", "<dari> <ke>", "Pindahkan posisi lagu di antrean.", "5 1"),
        ("shuffle", "", "Acak urutan antrean.", ""),
        ("clear", "", "Kosongkan antrean tanpa menghentikan lagu sekarang.", ""),
    ]),
    "lyrics": ("🎤", "Lirik & Karaoke", "Lirik, romaji, dan karaoke", [
        ("lyrics", "[judul]", "Buka panel lirik + romaji untuk lagu sekarang, atau cari judul lain. "
         "Pilih hasil dari menu dan ganti sumber lewat pemilih sumber.", "lemon kenshi yonezu"),
        ("karaoke", "", "Lirik berjalan mengikuti lagu. Offset bisa digeser ±0.5 detik.", ""),
    ]),
}
SOURCES_TEXT = ("LRCLIB · syncedlyrics · Better Lyrics · YouTube Music · Genius · "
                "YouTube CC · MusicBrainz · SimpMusic")


def _find(name: str):
    name = name.strip().lstrip("/").lower().removeprefix(PREFIX.lower())
    for key, (emoji, title, _, commands_) in CATEGORIES.items():
        for cmd in commands_:
            if cmd[0] == name:
                return emoji, title, cmd
    return None


def _usage(name: str, args: str) -> str:
    return f"/{name} {args}".rstrip()


def _home_embed(bot: "Stellar") -> discord.Embed:
    total = sum(len(c[3]) for c in CATEGORIES.values())
    embed = discord.Embed(color=ACCENT, title="✨ Stellar · Music & Karaoke", description=(
        "Bot musik YouTube dengan lirik tersinkron dan mode karaoke.\n\n"
        f"**Cara pakai:** setiap perintah bisa diketik sebagai `/play` atau `{PREFIX}play`.\n"
        f"**Mulai cepat:** masuk voice channel, lalu `/play judul lagu`.\n"
        "Pilih kategori di menu bawah untuk melihat semua perintah."))
    for emoji, title, summary, commands_ in CATEGORIES.values():
        names = " ".join(f"`{c[0]}`" for c in commands_)
        embed.add_field(name=f"{emoji} {title}", value=f"{summary}\n{names}", inline=True)
    embed.add_field(name="📖 Sumber lirik", value=SOURCES_TEXT, inline=False)
    if bot.user:
        embed.set_thumbnail(url=bot.user.display_avatar.url)
    embed.set_footer(text=f"{total} perintah · {PREFIX}help <perintah> untuk detail · "
                          "<wajib> [opsional]")
    return embed


def _category_embed(key: str) -> discord.Embed:
    emoji, title, summary, commands_ = CATEGORIES[key]
    embed = discord.Embed(color=ACCENT, title=f"{emoji} {title}", description=f"*{summary}*")
    for name, args, desc, example in commands_:
        value = desc
        if example:
            value += f"\n↳ contoh: `/{name} {example}`"
        embed.add_field(name=_usage(name, args), value=value, inline=False)
    embed.set_footer(text=f"<wajib> [opsional] · bisa juga diketik dengan {PREFIX} di depan")
    return embed


def _command_embed(emoji: str, title: str, cmd: tuple) -> discord.Embed:
    name, args, desc, example = cmd
    embed = discord.Embed(color=ACCENT, title=f"{emoji} /{name}", description=desc)
    embed.add_field(name="Penulisan", value=f"`{_usage(name, args)}`\n`{PREFIX}{name} {args}`".rstrip(),
                    inline=False)
    if example:
        embed.add_field(name="Contoh", value=f"`/{name} {example}`", inline=False)
    embed.set_footer(text=f"Kategori: {title} · <wajib> [opsional]")
    return embed


class CategorySelect(discord.ui.Select):
    def __init__(self) -> None:
        options = [discord.SelectOption(label="Beranda", value="home", emoji="✨",
                                        description="Ringkasan dan cara pakai")]
        options += [discord.SelectOption(label=title, value=key, emoji=emoji, description=summary)
                    for key, (emoji, title, summary, _) in CATEGORIES.items()]
        super().__init__(placeholder="📂 Pilih kategori perintah…", options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        key = self.values[0]
        embed = _home_embed(interaction.client) if key == "home" else _category_embed(key)
        await interaction.response.edit_message(embed=embed, view=self.view)


class HelpView(discord.ui.View):
    def __init__(self, author_id: int) -> None:
        super().__init__(timeout=180)
        self.author_id = author_id
        self.message: Optional[discord.Message] = None
        self.add_item(CategorySelect())

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(f"Ketik `{PREFIX}help` untuk membuka menu bantuanmu sendiri.",
                                                    ephemeral=True)
            return False
        return True

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


class General(commands.Cog):
    def __init__(self, bot: "Stellar") -> None:
        self.bot = bot

    @commands.hybrid_command(name="help", description="Lihat daftar perintah Stellar.")
    @app_commands.describe(perintah="Nama perintah untuk melihat detailnya, mis. play")
    async def help_command(self, ctx: commands.Context, perintah: Optional[str] = None) -> None:
        if perintah:
            found = _find(perintah)
            if not found:
                await ctx.send(f"Perintah `{perintah}` tidak ada. Ketik `{PREFIX}help` untuk daftar lengkap.",
                               ephemeral=True)
                return
            await ctx.send(embed=_command_embed(*found))
            return
        view = HelpView(ctx.author.id)
        view.message = await ctx.send(embed=_home_embed(self.bot), view=view)


async def setup(bot: "Stellar") -> None:
    await bot.add_cog(General(bot))
