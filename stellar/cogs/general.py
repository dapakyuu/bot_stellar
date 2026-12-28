"""Bantuan. Every command works as /name and st.name."""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

from ..config import PREFIX

if TYPE_CHECKING:
    from ..bot import Stellar


from .. import theme

ACCENT = theme.BRAND

# (name, arguments, what it does, example arguments)
CATEGORIES = {
    "play": ("🎵", "Putar Musik", "Mulai memutar dan menambah lagu", [
        ("play", "<judul / URL / playlist>", "Putar lagu, album, atau playlist YouTube/Spotify. Kalau sudah ada "
         "yang diputar, lagu masuk ke antrean.", "yoasobi idol"),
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
    "playlist": ("💾", "Playlist Tersimpan", "Simpan playlist sendiri, putar kapan saja", [
        ("playlist", "", f"Lihat semua playlist kamu. Di `{PREFIX}pl`, nama berspasi ditulis dalam tanda kutip: "
         f'`{PREFIX}pl play "Malam Minggu"`.', ""),
        ("playlist play", "<nama> [acak]", f"Putar playlist tersimpan. Acak: pilih True di slash, atau tambahkan "
         f"`yes` di `{PREFIX}pl play`.", "Favorit yes"),
        ("playlist show", "<nama>", "Lihat isi playlist, lengkap dengan tombol Putar dan Acak.", "Favorit"),
        ("playlist create", "<nama> [link]", "Buat playlist kosong, atau salin dari link playlist/album "
         "YouTube atau Spotify.", "Santai https://open.spotify.com/playlist/…"),
        ("playlist save", "<nama>", "Simpan lagu sekarang + seluruh antrean sebagai playlist baru.", '"Malam Minggu"'),
        ("playlist add", "<nama> [lagu]", "Tambah lagu ke playlist. Kosongkan lagu untuk menyimpan lagu yang "
         "sedang diputar. Tombol ❤️ di player menyimpan ke playlist Favorit.", "Favorit lemon kenshi yonezu"),
        ("playlist remove", "<nama> <nomor>", "Hapus satu lagu dari playlist.", "Favorit 3"),
        ("playlist rename", "<nama> <nama baru>", "Ganti nama playlist.", "Santai Santai Sore"),
        ("playlist delete", "<nama>", "Hapus playlist (ada konfirmasi).", "Santai"),
    ]),
    "lyrics": ("🎤", "Lirik & Karaoke", "Lirik, romaji, dan karaoke", [
        ("lyrics", "[judul]", "Buka panel lirik + romaji untuk lagu sekarang, atau cari judul lain. "
         "Pilih hasil dari menu dan ganti sumber lewat pemilih sumber.", "lemon kenshi yonezu"),
        ("karaoke", "", "Lirik berjalan mengikuti lagu. Offset bisa digeser ±0.5 detik.", ""),
    ]),
    "manga": ("📚", "Manga & Manhwa", "Baca manga, manhwa, dan manhua di Discord", [
        ("manga read", "<judul>", "Cari komik, lalu pilih sumber dan bahasa chapter Indonesia atau Inggris.",
         "kage no jitsuryokusha"),
        ("manga nhentai", "<kueri>", "Cari judul atau baca dari kode/tautan. Hasil dan halaman terlihat seisi kanal 18+.", ""),
        ("manga kode", "<kode>", "Baca galeri nHentai langsung di chat, terlihat seisi kanal 18+.", "706958"),
        ("manga search", "<komiku / shinigami / mangabuddy / comick> <judul>",
         "Baca di Discord lewat Komiku atau Shinigami (Indonesia), MangaBuddy (Inggris), atau Comick (keduanya).",
         "komiku Black Clover"),
        ("manhwa", "<judul>", "Cari dan baca manhwa (Korea) saja.", "the beginning after the end"),
        ("manhua", "<judul>", "Cari dan baca manhua (Tiongkok) saja.", "tales of demons and gods"),
        ("manga continue", "", "Lanjutkan dari halaman terakhir yang kamu baca.", ""),
        ("manga follow", "[judul]", "Ikuti judul lewat tombol 🔔 supaya dikabari saat ada chapter baru. "
         "Kosongkan judul untuk melihat daftar yang kamu ikuti.", ""),
        ("bacaan", "<ingin / sedang / selesai> [judul]", "Lihat daftar bacaan atau tambahkan judul dari MangaDex.", ""),
    ]),
    "anime": ("🎬", "Anime", "Informasi, jadwal, dan pencarian adegan", [
        ("anime", "<judul> [dewasa]", "Lihat judul, status, studio, dan sinopsis anime. Beri tanda kutip pada judul berspasi.", '"One Piece"'),
        ("animesong", "<judul>", "Lihat lagu OP/ED, artis, dan tautan AnimeThemes.", "One Piece"),
        ("airing", "[hari / minggu]", "Lihat jadwal tayang dalam WIB.", "minggu"),
        ("animeremind", "[aktif / mati / daftar] [judul]", "Lihat judul dan kanal pengingat atau hentikan lewat menu.", "aktif One Piece"),
        ("sauce", "<gambar>", "Cari anime dari lampiran JPEG, PNG, atau WebP hingga 5 MB.", ""),
        ("rekomendasi", "<anime / manga> <judul>", "Cari judul terkait lewat AniList.", "anime One Piece"),
        ("peringkat", "<anime / manga> [dewasa]", "Lihat peringkat judul dari AniList.", "anime"),
    ]),
    "komunitas": ("🎲", "Kuis & Koleksi", "Tebak judul, kumpulkan kartu, dan simpan profil", [
        ("animequiz", "", "Tebak anime dari potongan lagu OP/ED dalam 45 detik. Di luar voice channel, lagunya dikirim sebagai MP3.", ""),
        ("mangaquiz", "[cover / karakter]", "Tebak manga dari sampul atau nama karakter dari gambar.", "karakter"),
        ("quizscore", "", "Papan skor kuis server ini.", ""),
        ("gacha", "", "Klaim satu kartu karakter per hari WIB.", ""),
        ("koleksi", "", "Lihat koleksi kartu karakter.", ""),
        ("anilist", "[username]", "Tautkan atau lihat profil publik AniList milikmu.", ""),
    ]),
}
SOURCES_TEXT = ("LRCLIB · syncedlyrics · Better Lyrics · YouTube Music · Genius · "
                "YouTube CC · MusicBrainz")


def _find(name: str):
    name = name.strip().lstrip("/").lower().removeprefix(PREFIX.lower())
    for key, (emoji, title, _, commands_) in CATEGORIES.items():
        for cmd in commands_:
            if cmd[0] == name:
                return emoji, title, cmd
    return None


def _usage(name: str, args: str) -> str:
    return f"/{name} {args}".rstrip()


def _card(*items) -> discord.ui.Container:
    return discord.ui.Container(*items, accent_colour=ACCENT)


def _home(bot: "Stellar") -> list[discord.ui.Item]:
    total = sum(len(c[3]) for c in CATEGORIES.values())
    intro = ("### ✨ Stellar · Music & Karaoke\n"
             "Bot musik YouTube dengan lirik tersinkron, mode karaoke, dan pembaca manga.\n"
             f"-# Ketik sebagai `/play` atau `{PREFIX}play` · {total} perintah")
    head = (discord.ui.Section(intro, accessory=discord.ui.Thumbnail(bot.user.display_avatar.url))
            if bot.user else discord.ui.TextDisplay(intro))
    start = ("**🚀 Mulai cepat**\n"
             "`1` Masuk ke voice channel\n"
             "`2` Ketik `/play judul lagu`\n"
             "`3` Atur semuanya dari tombol di kartu player")
    cats = "\n".join(f"{emoji} **{title}** · {summary}\n-# " + " ".join(f"`{c[0]}`" for c in cmds)
                     for emoji, title, summary, cmds in CATEGORIES.values())
    return [head, discord.ui.Separator(), discord.ui.TextDisplay(start), discord.ui.Separator(),
            discord.ui.TextDisplay(cats), discord.ui.Separator(),
            discord.ui.TextDisplay(f"**📖 Sumber lirik**\n-# {SOURCES_TEXT}")]


def _category(key: str) -> list[discord.ui.Item]:
    emoji, title, summary, commands_ = CATEGORIES[key]
    lines = []
    for name, args, desc, example in commands_:
        line = f"**`{_usage(name, args)}`**\n{desc}"
        if example:
            line += f"\n-# contoh: `/{name} {example}`"
        lines.append(line)
    return [discord.ui.TextDisplay(f"### {emoji} {title}\n-# {summary}"), discord.ui.Separator(),
            discord.ui.TextDisplay("\n\n".join(lines))]


def _command_view(emoji: str, title: str, cmd: tuple) -> discord.ui.LayoutView:
    name, args, desc, example = cmd
    prefixed = f"{PREFIX}{name} {args}".rstrip()
    body = f"**Penulisan**\n`{_usage(name, args)}`\n`{prefixed}`"
    if example:
        body += f"\n\n**Contoh**\n`/{name} {example}`"
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(_card(
        discord.ui.TextDisplay(f"### {emoji} /{name}\n{desc}"), discord.ui.Separator(),
        discord.ui.TextDisplay(body),
        discord.ui.TextDisplay(f"-# Kategori: {title} · <wajib> [opsional]")))
    return view


class CategorySelect(discord.ui.Select):
    def __init__(self, current: str = "home") -> None:
        options = [discord.SelectOption(label="Beranda", value="home", emoji="✨",
                                        description="Ringkasan dan cara pakai", default=current == "home")]
        options += [discord.SelectOption(label=title, value=key, emoji=emoji, description=summary,
                                         default=current == key)
                    for key, (emoji, title, summary, _) in CATEGORIES.items()]
        super().__init__(placeholder="📂 Pilih kategori perintah…", options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        view: HelpView = self.view  # type: ignore[assignment]
        view.build(interaction.client, self.values[0])
        await interaction.response.edit_message(view=view)


class HelpView(theme.TimeoutLayout):
    """Help card with a category picker; disabled after 3 minutes."""

    def __init__(self, bot: "Stellar", author_id: int) -> None:
        super().__init__(timeout=180, owner_id=author_id)
        self.build(bot, "home")

    def build(self, bot, key: str) -> None:
        self.clear_items()
        items = _home(bot) if key == "home" else _category(key)
        self.add_item(_card(
            *items, discord.ui.Separator(),
            discord.ui.ActionRow(CategorySelect(key)),
            discord.ui.TextDisplay(f"-# `{PREFIX}help <perintah>` untuk detail · <wajib> [opsional]")))


class General(commands.Cog):
    def __init__(self, bot: "Stellar") -> None:
        self.bot = bot

    @commands.hybrid_command(name="help", description="Lihat daftar perintah Stellar.")
    @app_commands.describe(perintah="Nama perintah untuk melihat detailnya, mis. play")
    async def help_command(self, ctx: commands.Context, perintah: Optional[str] = None) -> None:
        if perintah:
            found = _find(perintah)
            if not found:
                await ctx.send(embed=theme.error(f"Perintah `{perintah}` tidak ditemukan.",
                                                 f"Ketik `{PREFIX}help` untuk melihat daftar lengkap."),
                               ephemeral=True)
                return
            await ctx.send(view=_command_view(*found), ephemeral=True)
            return
        view = HelpView(self.bot, ctx.author.id)
        view.message = await ctx.send(view=view, ephemeral=True)


async def setup(bot: "Stellar") -> None:
    await bot.add_cog(General(bot))
