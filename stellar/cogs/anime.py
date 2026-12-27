"""Anime catalogue, schedules, scene lookup, quizzes, and collections."""
from __future__ import annotations

import asyncio
import io
import logging
import random
import re
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import quote

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import theme
from ..anime.anilist import AniList, title, visible
from ..anime.animethemes import AnimeThemes
from ..anime.clip import make_clip, to_mp3
from ..anime.store import AnimeStore
from ..anime.trace import Trace
from ..checks import age_restricted
from ..http import ServiceError
from ..manga.ui import short

log = logging.getLogger("stellar.anime")
WIB = timezone(timedelta(hours=7), "WIB")
Kind = Literal["anime", "manga"]
ReadingStatus = Literal["ingin", "sedang", "selesai"]
READING_STATUS = {"ingin": "Ingin dibaca", "sedang": "Sedang dibaca", "selesai": "Selesai"}
STATUS = {
    "FINISHED": "Tamat", "RELEASING": "Sedang tayang", "NOT_YET_RELEASED": "Belum tayang",
    "CANCELLED": "Dibatalkan", "HIATUS": "Hiatus",
}


def answer_key(value: str) -> str:
    decoded = unicodedata.normalize("NFKD", value.casefold())
    return "".join(c for c in decoded if c.isalnum())


def media_link(media: dict) -> str:
    kind = "manga" if media.get("type") == "MANGA" else "anime"
    return f"[{short(title(media), 120)}](https://anilist.co/{kind}/{media['id']})"


def catalogue_card(heading: str, rows: list[dict]):
    lines = [f"{i}. {media_link(media)} · {media.get('averageScore') or '–'}/100"
             for i, media in enumerate(rows[:12], 1)]
    return theme.card(f"### {heading}\n" + ("\n".join(lines) or "Tidak ada hasil."))


def image_card(text: str, url: str | None):
    view = discord.ui.LayoutView(timeout=None)
    display = (discord.ui.Section(text, accessory=discord.ui.Thumbnail(url))
               if url and url.startswith("https://s4.anilist.co/") else discord.ui.TextDisplay(text))
    view.add_item(discord.ui.Container(display, accent_colour=theme.BRAND))
    return view


@dataclass
class QuizRound:
    keys: set[str]
    name: str
    expires: float
    timer: asyncio.Task | None = None
    song: str = ""                                  # song quiz: told with the answer
    audio: discord.AudioSource | None = None

    @property
    def answer(self) -> str:
        return f"**{short(self.name, 120)}**" + (f" ({short(self.song, 140)})" if self.song else "")


class AnimeCog(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot
        self.api = AniList(bot.session)
        self.themes = AnimeThemes(bot.session)
        self.trace = Trace(bot.session)
        self.store = AnimeStore()
        self.rounds: dict[int, QuizRound | None] = {}
        self.audio_quizzes: set[int] = set()     # guilds: a bot has one voice channel per server

    async def cog_load(self) -> None:
        self.check_reminders.start()

    async def cog_unload(self) -> None:
        self.check_reminders.cancel()
        for round_ in self.rounds.values():
            if round_ and round_.timer:
                round_.timer.cancel()
        self.rounds.clear()
        await self.store.close()

    async def _find(self, ctx: commands.Context, name: str, kind: str = "ANIME", adult_only: bool = False):
        allowed = age_restricted(ctx.channel)
        if adult_only and not allowed:
            raise ServiceError("Pencarian khusus dewasa hanya tersedia di kanal 18+.")
        if not name.strip():
            raise ServiceError("Masukkan judul yang ingin dicari.")
        adult = True if adult_only else None if allowed else False
        token = re.fullmatch(r"anilist:([1-9][0-9]{0,8})", name.strip())
        return await self.api.search(name, kind, adult, media_id=int(token[1]) if token else None)

    async def _anime_choices(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        query = current.strip()
        if len(query) < 2:
            return []
        allowed = age_restricted(interaction.channel)
        adult_only = getattr(interaction.namespace, "dewasa", False) is True
        if adult_only and not allowed:
            return []
        try:
            async with asyncio.timeout(2.4):
                rows = await self.api.suggestions(query, True if adult_only else None if allowed else False)
        except (ServiceError, TimeoutError):
            return []
        choices = []
        for item in rows:
            year = (item.get("startDate") or {}).get("year")
            details = " · ".join(str(value) for value in (year, item.get("format")) if value)
            suffix = f" ({details}, #{item['id']})" if details else f" (#{item['id']})"
            label = title(item)[:100 - len(suffix)] + suffix
            choices.append(app_commands.Choice(name=label, value=f"anilist:{item['id']}"))
        return choices

    @commands.hybrid_command(description="Cari informasi anime di AniList.")
    @app_commands.autocomplete(judul=_anime_choices)
    async def anime(self, ctx: commands.Context, judul: str, dewasa: bool = False) -> None:
        await ctx.defer()
        media = await self._find(ctx, judul, adult_only=dewasa)
        if not media:
            await ctx.send(embed=theme.warning("Anime tidak ditemukan."), ephemeral=True)
            return
        studios = ", ".join(node["name"] for node in media["studios"]["nodes"])
        genres = ", ".join(media.get("genres") or [])
        status = STATUS.get(media.get("status"), "–")
        description = re.sub(r"</?[A-Za-z][^>]*>", " ", media.get("description") or "")
        text = (f"### {media_link(media)}\n{status} · {media.get('episodes') or '–'} episode"
                f" · {media.get('averageScore') or '–'}/100\n"
                f"-# Studio: {short(studios or '–', 180)} · Genre: {short(genres or '–', 160)}\n"
                f"{short(description, 1800)}")
        await ctx.send(view=image_card(text, (media.get("coverImage") or {}).get("large")))

    @commands.hybrid_command(description="Lihat lagu pembuka dan penutup sebuah anime.")
    @app_commands.autocomplete(judul=_anime_choices)
    async def animesong(self, ctx: commands.Context, *, judul: str) -> None:
        await ctx.defer()
        anime = await self._find(ctx, judul)
        if not anime:
            await ctx.send(embed=theme.warning("Anime tidak ditemukan."), ephemeral=True)
            return
        rows = await self.themes.themes(anime["id"])
        if not rows:
            await ctx.send(embed=theme.warning("Daftar OP/ED anime ini belum ada di AnimeThemes."), ephemeral=True)
            return
        view = theme.TimeoutLayout(owner_id=ctx.author.id)
        menu = discord.ui.Select(placeholder="Pilih lagu pembuka atau penutup", options=[
            discord.SelectOption(label=label[:100], value=str(i)) for i, (label, _, _) in enumerate(rows[:25])
        ])

        async def show_song(interaction: discord.Interaction) -> None:
            label, _, url = rows[int(menu.values[0])]
            await interaction.response.send_message(view=theme.card(f"[{short(label, 140)}]({url})"), ephemeral=True)

        menu.callback = show_song
        view.add_item(discord.ui.Container(discord.ui.TextDisplay(f"### OP/ED · {short(title(anime), 140)}"),
                                           discord.ui.ActionRow(menu), accent_colour=theme.BRAND))
        view.message = await ctx.send(view=view)

    @commands.hybrid_command(description="Lihat jadwal anime dalam WIB.")
    async def airing(self, ctx: commands.Context, periode: Literal["hari", "minggu"] = "hari") -> None:
        await ctx.defer()
        start = datetime.now(WIB).replace(hour=0, minute=0, second=0, microsecond=0)
        if periode == "minggu":
            start -= timedelta(days=start.weekday())
        end = start + timedelta(days=7 if periode == "minggu" else 1)
        rows = await self.api.schedule(int(start.timestamp()), int(end.timestamp()), age_restricted(ctx.channel))
        lines = []
        for row in rows[:15]:
            when = datetime.fromtimestamp(row["airingAt"], WIB).strftime("%d/%m %H:%M")
            lines.append(f"- `{when}` {media_link(row['media'])} · Ep. {row['episode']}")
        body = "\n".join(lines) or "Belum ada jadwal yang tersedia."
        if len(rows) > 15:
            body += "\n-# Menampilkan 15 jadwal pertama."
        await ctx.send(view=theme.card(f"### Jadwal {periode} ini · WIB\n{body}"))

    @commands.hybrid_command(description="Aktifkan atau matikan pengingat episode anime di kanal ini.")
    @commands.guild_only()
    @app_commands.autocomplete(judul=_anime_choices)
    async def animeremind(self, ctx: commands.Context, aksi: Literal["aktif", "mati", "daftar"] = "daftar",
                          *, judul: str = "") -> None:
        await ctx.defer(ephemeral=True)
        if aksi == "daftar":
            rows = await self.store.reminders(ctx.author.id)
            try:
                names = await self.api.reminder_titles([media for media, _ in rows[:20]],
                                                        age_restricted(ctx.channel)) if rows else {}
            except ServiceError:
                names = {}
            view = self._reminder_view(ctx.author.id, rows, names)
            view.message = await ctx.send(view=view, ephemeral=True)
            return
        media_id = int(judul) if aksi == "mati" and re.fullmatch(r"[0-9]{1,9}", judul) else None
        media = await self._find(ctx, judul) if media_id is None else None
        if media:
            media_id = media["id"]
        elif aksi == "aktif" or media_id is None:
            raise ServiceError("Anime tidak ditemukan. Masukkan judul atau ID untuk mematikan pengingat.")
        if aksi == "aktif":
            existing = await self.store.reminders(ctx.author.id)
            if len(existing) >= 20 and all(media_id != row[0] for row in existing):
                raise ServiceError("Batas pengingat adalah 20 anime.")
            await self.store.remind(ctx.author.id, media_id, ctx.channel.id, int(time.time()), bool(media["isAdult"]))
        else:
            await self.store.unremind(ctx.author.id, media_id)
        label = short(title(media), 120) if media else f"#{media_id}"
        await ctx.send(embed=theme.success(f"Pengingat {label} {'diaktifkan' if aksi == 'aktif' else 'dimatikan'}."),
                       ephemeral=True)

    def _reminder_view(self, user_id: int, rows: list[tuple[int, int]], names: dict[int, str]):
        view = theme.TimeoutLayout(owner_id=user_id)
        if not rows:
            view.add_item(discord.ui.TextDisplay("Belum ada pengingat."))
            return view
        shown = rows[:20]
        def label(media: int) -> str:
            return names.get(media, f"AniList #{media}")

        body = "\n".join(f"- **{short(label(media), 95)}** → <#{channel}>" for media, channel in shown)
        menu = discord.ui.Select(placeholder="Pilih pengingat untuk dihentikan", options=[
            discord.SelectOption(label=label(media)[:100], description=f"AniList #{media}", value=str(i))
            for i, (media, _) in enumerate(shown)
        ])

        async def remove(interaction: discord.Interaction) -> None:
            media, channel = shown[int(menu.values[0])]
            await interaction.response.defer()
            if view.is_finished():
                return
            view.stop()
            removed = await self.store.unremind(user_id, media, channel)
            current = await self.store.reminders(user_id)
            replacement = self._reminder_view(user_id, current, names)
            replacement.message = interaction.message
            await interaction.edit_original_response(view=replacement)
            text = "Pengingat dihentikan." if removed else "Pengingat ini sudah berubah. Daftar diperbarui."
            await interaction.followup.send(text, ephemeral=True)

        menu.callback = remove
        view.add_item(discord.ui.Container(discord.ui.TextDisplay(f"### Pengingat episode\n{body}"),
                                           discord.ui.ActionRow(menu), accent_colour=theme.BRAND))
        return view

    @tasks.loop(minutes=30)
    async def check_reminders(self) -> None:
        groups = defaultdict(list)
        for user, media, channel, since, adult in await self.store.reminders():
            groups[media].append((user, channel, since, adult))
        now = int(time.time())
        for media, subscribers in groups.items():
            start = max(now - 7 * 86400, min(since for _, _, since, _ in subscribers) + 1)
            try:
                rows = await self.api.schedule(start, now + 1, True, media_id=media)
            except ServiceError as exc:
                log.info("Episode reminder postponed: %s", exc)
                break
            for row in rows:
                for user, channel_id, since, adult in subscribers:
                    channel = self.bot.get_channel(channel_id)
                    if (not channel or row["airingAt"] <= since
                            or not visible(row["media"], adult and age_restricted(channel))):
                        continue
                    if not await self.store.claim_reminder(user, media, channel_id, row["airingAt"]):
                        continue
                    try:
                        await channel.send(
                            f"<@{user}> {media_link(row['media'])} · Episode {row['episode']} sudah dijadwalkan tayang.",
                            allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=user)]))
                    except discord.HTTPException as exc:
                        log.info("Unable to send episode reminder: %s", exc)

    @check_reminders.before_loop
    async def wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    @commands.hybrid_command(description="Cari asal adegan dari gambar anime.")
    async def sauce(self, ctx: commands.Context, gambar: discord.Attachment) -> None:
        await ctx.defer(ephemeral=True)
        rows = await self.trace.search(gambar)
        adult = age_restricted(ctx.channel)
        found = next((row for row in rows if isinstance(row.get("anilist"), dict)
                      and visible(row["anilist"], adult)), None)
        if not found:
            await ctx.send(embed=theme.warning("Adegan tidak ditemukan untuk kanal ini."), ephemeral=True)
            return
        seconds = max(0, int(found.get("from") or 0))
        position = f"{seconds // 60}:{seconds % 60:02}"
        similarity = float(found.get("similarity") or 0)
        await ctx.send(view=theme.card(
            f"### {media_link(found['anilist'])}\nEpisode {found.get('episode') or '–'} · {position}"
            f" · Kemiripan {similarity:.0%}"), ephemeral=True)

    @commands.hybrid_command(description="Cari rekomendasi anime atau manga terkait dari AniList.")
    async def rekomendasi(self, ctx: commands.Context, jenis: Kind, *, judul: str) -> None:
        await ctx.defer()
        media = await self._find(ctx, judul, jenis.upper())
        if not media:
            await ctx.send(embed=theme.warning("Judul tidak ditemukan."), ephemeral=True)
            return
        rows = await self.api.recommendations(media["id"], age_restricted(ctx.channel))
        await ctx.send(view=catalogue_card(f"Rekomendasi · {short(title(media), 120)}", rows))

    @commands.hybrid_command(description="Lihat peringkat anime atau manga di AniList.")
    async def peringkat(self, ctx: commands.Context, jenis: Kind, dewasa: bool = False) -> None:
        await ctx.defer()
        allowed = age_restricted(ctx.channel)
        if dewasa and not allowed:
            raise ServiceError("Peringkat dewasa hanya tersedia di kanal 18+.")
        rows = await self.api.ranked(jenis.upper(), True if dewasa else None if allowed else False)
        await ctx.send(view=catalogue_card(f"Peringkat {jenis}", rows))

    @commands.hybrid_command(description="Lihat atau ubah daftar bacaan dari MangaDex.")
    async def bacaan(self, ctx: commands.Context, status: ReadingStatus, *, judul: str = "") -> None:
        await ctx.defer(ephemeral=True)
        if not judul.strip():
            rows = await self.store.reading(ctx.author.id, status)
            lines = "\n".join(f"- [{short(name, 120)}](https://mangadex.org/title/{id_})" for id_, name in rows[:15])
            await ctx.send(view=theme.card(f"### {READING_STATUS[status]}\n{lines or 'Daftar ini masih kosong.'}"),
                           ephemeral=True)
            return
        manga = self.bot.get_cog("MangaCog")
        candidates = await manga.api.search(judul)
        if not candidates:
            raise ServiceError("Judul tidak ditemukan di MangaDex.")
        view = theme.TimeoutLayout(owner_id=ctx.author.id)
        menu = discord.ui.Select(placeholder="Pilih judul untuk disimpan", options=[
            discord.SelectOption(label=item.title[:100], value=str(i)) for i, item in enumerate(candidates[:15])
        ])

        async def save(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            if view.is_finished():
                return
            view.stop()
            item = candidates[int(menu.values[0])]
            await self.store.read_status(interaction.user.id, item.id, item.title, status)
            await interaction.edit_original_response(
                view=theme.card(f"**{short(item.title, 120)}** disimpan di **{READING_STATUS[status]}**.", theme.SUCCESS))

        menu.callback = save
        view.add_item(discord.ui.Container(discord.ui.TextDisplay(f"### {READING_STATUS[status]}"),
                                           discord.ui.ActionRow(menu), accent_colour=theme.BRAND))
        view.message = await ctx.send(view=view, ephemeral=True)

    @commands.hybrid_command(description="Tautkan atau lihat profil AniList publik.")
    async def anilist(self, ctx: commands.Context, username: str = "") -> None:
        await ctx.defer(ephemeral=True)
        if username:
            user = await self.api.user(username.strip())
            if not user:
                raise ServiceError("Username AniList tidak ditemukan.")
            await self.store.profile(ctx.author.id, user["id"], user["name"])
        profile = await self.store.profile(ctx.author.id)
        if not profile:
            await ctx.send(embed=theme.warning("Belum ada profil. Masukkan username AniList kamu."), ephemeral=True)
            return
        _, name = profile
        await ctx.send(view=theme.card(f"Profil publik: [{short(name, 60)}](https://anilist.co/user/{quote(name, safe='')}/)"),
                       ephemeral=True)

    @commands.hybrid_command(description="Klaim satu kartu karakter gratis per hari WIB.")
    async def gacha(self, ctx: commands.Context) -> None:
        await ctx.defer()
        pool = await self.api.pool(random.randint(1, 5), "ANIME")
        characters = [person for item in pool for person in item["characters"]["nodes"] if person["name"].get("full")]
        if not characters:
            raise ServiceError("Kartu karakter sedang tidak tersedia.")
        person = random.choice(characters)
        day = datetime.now(WIB).date().isoformat()
        if not await self.store.claim_character(ctx.author.id, day, person):
            await ctx.send(embed=theme.warning("Jatah kartu hari ini sudah dipakai. Kembali setelah tengah malam WIB."),
                           ephemeral=True)
            return
        text = f"### Kartu baru\n[{short(person['name']['full'], 120)}](https://anilist.co/character/{person['id']})"
        await ctx.send(view=image_card(text, (person.get("image") or {}).get("large")))

    @commands.hybrid_command(description="Lihat koleksi kartu karakter milikmu.")
    async def koleksi(self, ctx: commands.Context) -> None:
        await ctx.defer(ephemeral=True)
        rows = await self.store.collection(ctx.author.id)
        lines = "\n".join(f"- [{short(name, 90)}](https://anilist.co/character/{id_}) ×{count}"
                          for id_, name, count in rows)
        await ctx.send(view=theme.card(f"### Koleksi kartu\n{lines or 'Klaim kartu pertama dengan /gacha.'}"), ephemeral=True)

    @commands.hybrid_command(description="Tebak anime dari potongan lagu OP/ED, lewat voice channel atau MP3.")
    @commands.guild_only()
    async def animequiz(self, ctx: commands.Context) -> None:
        in_voice = bool(ctx.author.voice and ctx.author.voice.channel)
        if ctx.channel.id in self.rounds:
            raise ServiceError("Masih ada kuis aktif di kanal ini.")
        if not in_voice:
            await self._start_file_quiz(ctx)
            return
        if ctx.guild.id in self.audio_quizzes:
            raise ServiceError("Masih ada kuis aktif di voice channel server ini.")
        self.audio_quizzes.add(ctx.guild.id)
        self.rounds[ctx.channel.id] = None
        try:
            await self._start_audio_quiz(ctx)
        finally:
            if self.rounds.get(ctx.channel.id) is None:      # never started
                self.rounds.pop(ctx.channel.id, None)
                await self._end_audio(ctx.guild, None)

    async def _pick_song(self):
        """A random anime song: (raw clip, song label, anime name, accepted answers)."""
        pool = await self.api.pool(random.randint(1, 5), "ANIME")
        random.shuffle(pool)
        for media in pool[:4]:
            songs = await self.themes.themes(media["id"])
            if songs:
                label, song, _ = random.choice(songs)
                names = media["title"]
                clip = await make_clip(song, f"{label.split(' · ', 1)[-1]} {names.get('romaji') or title(media)}")
                if clip:
                    aliases = [*names.values(), *(media.get("synonyms") or [])]
                    keys = {key for alias in aliases if alias and (key := answer_key(alias))}
                    return clip, label, title(media), keys
        raise ServiceError("Potongan lagu gagal disiapkan dari YouTube. Coba lagi sebentar lagi.")

    async def _start_file_quiz(self, ctx: commands.Context) -> None:
        """The clip as an MP3 in the channel, for someone who is not in a voice channel."""
        channel_id = ctx.channel.id
        self.rounds[channel_id] = None
        try:
            await ctx.defer()
            clip, label, name, keys = await self._pick_song()
            mp3 = await to_mp3(clip)
            if not mp3:
                raise ServiceError("Potongan lagu gagal disiapkan. Coba lagi sebentar lagi.")
            # A normal embed: Discord shows its audio player only on messages without Components V2.
            await ctx.send(
                embed=theme.notice("Lagu ini dari anime apa? Putar MP3-nya, lalu ketik jawaban di kanal ini.",
                                   title="Kuis · 45 detik"),
                file=discord.File(io.BytesIO(mp3), "kuis-lagu.mp3"))
            round_ = QuizRound(keys, name, time.monotonic() + 45, song=label)
            self.rounds[channel_id] = round_
            round_.timer = asyncio.create_task(self._expire(ctx.channel, round_))
        finally:
            if self.rounds.get(channel_id) is None:
                self.rounds.pop(channel_id, None)

    async def _start_audio_quiz(self, ctx: commands.Context) -> None:
        def busy() -> bool:
            voice = ctx.guild.voice_client
            return bool(voice and (voice.is_playing() or voice.is_paused()) or
                        (player := self.bot.players.get(ctx.guild.id)) and (player.current or player.queue or player.lock.locked()))
        if busy():
            raise ServiceError("Tunggu sampai musik dan antrean selesai sebelum memulai kuis anime.")
        await ctx.defer()
        if not await self.bot.connect_to(ctx.author):
            raise ServiceError("Stellar tidak bisa masuk ke voice channel kamu.")
        player = self.bot.get_player(ctx.guild)
        player.text_channel = player.text_channel or ctx.channel
        player.cancel_idle()
        clip, label, name, keys = await self._pick_song()
        voice = ctx.guild.voice_client
        if not voice or not voice.is_connected() or busy():
            raise ServiceError("Kuis dibatalkan karena musik lain mulai diputar atau Stellar keluar dari voice channel.")
        audio = discord.PCMVolumeTransformer(discord.PCMAudio(io.BytesIO(clip)), volume=player.volume)
        await ctx.send(view=theme.card(
            f"### 🎧 Kuis · 45 detik\nLagu ini dari anime apa? Dengarkan potongannya di {voice.channel.mention}.\n"
            "-# Ketik jawaban di kanal ini."))
        if busy():
            raise ServiceError("Kuis dibatalkan karena musik lain mulai diputar.")
        loop = asyncio.get_running_loop()
        voice.play(audio, after=lambda _: asyncio.run_coroutine_threadsafe(self._play_queue(ctx.guild), loop))
        round_ = QuizRound(keys, name, time.monotonic() + 45, song=label, audio=audio)
        self.rounds[ctx.channel.id] = round_
        round_.timer = asyncio.create_task(self._expire(ctx.channel, round_))

    async def _play_queue(self, guild: discord.Guild) -> None:
        """Songs added while the clip was playing start as soon as it ends."""
        player = self.bot.players.get(guild.id)
        if player and player.queue and not player.current:
            await player.play_next()

    async def _end_audio(self, guild: discord.Guild, round_: QuizRound | None) -> None:
        """Stop the clip and give the voice channel back to the music player."""
        self.audio_quizzes.discard(guild.id)
        voice = guild.voice_client
        if round_ and voice and voice.source is round_.audio:
            voice.stop()
        player = self.bot.players.get(guild.id)
        if not player or player.current:
            return
        if player.queue:
            await self._play_queue(guild)
        else:
            player.schedule_idle()

    @commands.hybrid_command(description="Tebak judul manga atau karakter dari gambar.")
    @commands.guild_only()
    async def mangaquiz(self, ctx: commands.Context, mode: Literal["cover", "karakter"] = "cover") -> None:
        await self._start_quiz(ctx, mode)

    async def _start_quiz(self, ctx: commands.Context, mode: str) -> None:
        channel_id = ctx.channel.id
        if channel_id in self.rounds:
            raise ServiceError("Masih ada kuis aktif di kanal ini.")
        self.rounds[channel_id] = None
        try:
            await ctx.defer()
            pool = await self.api.pool(random.randint(1, 5), "MANGA")
            random.shuffle(pool)
            options = await self._quiz_options(mode, pool)
            if not options:
                raise ServiceError("Soal kuis sedang tidak tersedia.")
            prompt, image, name, aliases = options
            await ctx.send(view=image_card(f"### Kuis · 45 detik\n{prompt}\n-# Ketik jawaban di kanal ini.", image))
            round_ = QuizRound({answer_key(alias) for alias in aliases if alias}, name, time.monotonic() + 45)
            self.rounds[channel_id] = round_
            round_.timer = asyncio.create_task(self._expire(ctx.channel, round_))
        finally:
            if self.rounds.get(channel_id) is None:
                self.rounds.pop(channel_id, None)

    async def _quiz_options(self, mode: str, pool: list[dict]):
        for media in pool[:5]:
            name = title(media)
            aliases = [*media["title"].values(), *(media.get("synonyms") or [])]
            if mode == "cover":
                image = (media.get("coverImage") or {}).get("large") or ""
                if image.startswith("https://s4.anilist.co/"):
                    return "Apa judul manga pada sampul ini?", image, name, aliases
            else:
                for person in media["characters"]["nodes"]:
                    image = (person.get("image") or {}).get("large") or ""
                    if person["name"].get("full") and image.startswith("https://s4.anilist.co/"):
                        name = person["name"]["full"]
                        return "Siapa nama karakter ini?", image, name, list(person["name"].values())
        return None

    async def _expire(self, channel, round_: QuizRound) -> None:
        await asyncio.sleep(max(0, round_.expires - time.monotonic()))
        if self.rounds.get(channel.id) is round_:
            self.rounds.pop(channel.id)
            try:
                await channel.send(view=theme.card(f"Waktu habis. Jawabannya {round_.answer}."))
            except discord.HTTPException:
                log.info("Could not send quiz timeout to channel %s", channel.id)
            finally:
                if round_.audio:
                    await self._end_audio(channel.guild, round_)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not message.guild or message.author.bot:
            return
        round_ = self.rounds.get(message.channel.id)
        if not round_ or time.monotonic() >= round_.expires:
            return
        guess = answer_key(message.content)
        if not guess or guess not in round_.keys:
            return
        # Claim before the first await so a second correct message cannot award another point.
        self.rounds.pop(message.channel.id)
        if round_.timer:
            round_.timer.cancel()
        try:
            await self.store.point(message.guild.id, message.author.id)
            await message.channel.send(view=theme.card(
                f"**{short(message.author.display_name, 80)}** benar! Jawabannya {round_.answer}. +1 poin",
                theme.SUCCESS))
        finally:
            if round_.audio:
                await self._end_audio(message.guild, round_)

    @commands.hybrid_command(description="Lihat papan skor kuis di server ini.")
    @commands.guild_only()
    async def quizscore(self, ctx: commands.Context) -> None:
        await ctx.defer()
        rows = await self.store.scores(ctx.guild.id)
        lines = "\n".join(f"{i}. <@{user}> · {points} poin" for i, (user, points) in enumerate(rows, 1))
        await ctx.send(view=theme.card(f"### Papan skor kuis\n{lines or 'Belum ada poin.'}"))


async def setup(bot) -> None:
    await bot.add_cog(AnimeCog(bot))
