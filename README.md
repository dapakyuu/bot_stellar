# Stellar

Bot Discord musik dan karaoke. Memutar lagu dan playlist YouTube, punya media player dengan tombol, serta panel lirik + romaji Jepang yang mengikuti lagu (karaoke). Setiap perintah tersedia sebagai slash command `/perintah` dan perintah chat `st.perintah`.

## Fitur

- **Musik YouTube**: judul, URL video, URL playlist (dimuat dalam hitungan detik), pencarian 10 hasil, autoplay lagu terkait dari YouTube Mix.
- **Media player**: kartu gambar dengan cover, warna aksen dari cover, progress bar yang diperbarui berkala, dan tombol ⏮ ⏯ ⏭ ⏹ 🔀 🔁 🔉 🔊 ♾ 🎤 📜 ➕ serta pilihan filter audio. Tombol tetap berfungsi setelah bot restart.
- **Kontrol lengkap**: seek, maju/mundur, replay, previous, loop lagu/antrean, volume 0–150%, filter (bass boost, nightcore, vaporwave, 8D, karaoke/kurangi vokal), atur antrean (remove, move, shuffle, clear, skipto).
- **Lirik & karaoke** (fitur extension Stellar + sumber tambahan): Smart Search mencari ke semua sumber sekaligus, yaitu LRCLIB, [syncedlyrics](https://github.com/moehmeni/syncedlyrics) (Musixmatch, NetEase, Megalobiz), [Better Lyrics](https://docs.betterlyrics.org/) (+ Kugou), YouTube Music ([ytmusicapi](https://ytmusicapi.readthedocs.io/)), Genius ([LyricsGenius](https://github.com/johnwmillr/LyricsGenius)), subtitle video YouTube (cara [YouTube-to-Synced-Lyrics](https://github.com/SharnavM/YouTube-to-Synced-Lyrics), lewat yt-dlp), MusicBrainz, dan SimpMusic. Semua hasil masuk satu dropdown, paling atas yang paling mirip judul, artis, dan durasi lagu. Pencarian manual punya pilihan sumber di atas dropdown hasil. Juga ada cari via Video ID SimpMusic, tanda SYNC, karaoke ON/OFF, offset ±0.5 detik, romaji di bawah baris Jepang, lirik plain dan instrumental, otomatis mencari ulang saat lagu berganti.
- Keluar otomatis saat tidak ada aktivitas atau voice channel kosong.

## Perintah

| Perintah | Fungsi |
|---|---|
| `play <judul/URL/playlist>` | Putar atau tambah ke antrean |
| `playnext <…>` | Sisipkan setelah lagu saat ini |
| `search <kata>` | Pilih dari 10 hasil YouTube |
| `join` · `leave` | Masuk / keluar voice channel |
| `pause` · `resume` · `skip` · `skipto <no>` · `previous` · `replay` · `stop` | Kontrol pemutaran |
| `seek <1:30>` · `forward [detik]` · `rewind [detik]` | Pindah posisi lagu |
| `volume <0-150>` · `loop [off/track/queue]` · `autoplay` · `filter <nama>` | Pengaturan pemutaran |
| `queue` · `remove <no>` · `move <dari> <ke>` · `shuffle` · `clear` | Kelola antrean |
| `nowplaying` | Pindahkan media player ke bawah chat |
| `lyrics [judul]` | Panel lirik + romaji (lagu saat ini atau cari judul) |
| `karaoke` | Panel karaoke yang berjalan mengikuti lagu |
| `help` | Daftar perintah |

## Struktur proyek

```
main.py                    entry point
stellar/
  bot.py                   kelas bot: player per server, media player, panel lirik, voice
  config.py · checks.py    pengaturan .env dan pengecekan perintah
  cogs/                    perintah (slash + st.): playback, queue, lyrics, general
  music/                   player.py (YouTube, antrean, filter) · ui.py (kartu dan tombol)
  lyrics/                  client.py (Smart Search) · matching.py (pembersihan judul, skor)
                           models.py · ui.py (panel karaoke)
    sources/               lrclib · synced · betterlyrics · ytmusic · genius · captions
                           musicbrainz · simpmusic
```

Perintah baru cukup ditambahkan ke salah satu cog sebagai `@commands.hybrid_command`, maka otomatis tersedia sebagai `/perintah` dan `st.perintah`.

> **SimpMusic:** API resminya menolak semua klien selain aplikasi SimpMusic (`403 This API is only available to SimpMusic clients`), jadi sumber ini hampir selalu kosong dan hanya dipakai sebagai cadangan terakhir.

## Persiapan Discord

1. Di [Discord Developer Portal](https://discord.com/developers/applications), buat **Application** → **Bot**, salin tokennya.
2. Di **Bot > Privileged Gateway Intents**, aktifkan **Message Content Intent** (wajib untuk perintah `st.`).
3. Di **OAuth2 > URL Generator**, pilih scope `bot` dan `applications.commands`, izin `View Channels`, `Send Messages`, `Embed Links`, `Attach Files`, `Connect`, `Speak`, `Use Application Commands`.

## Jalan secara lokal

Butuh Python 3.11+ dan [FFmpeg](https://ffmpeg.org/download.html) di PATH.

```bash
cp .env.example .env      # isi DISCORD_TOKEN
python -m venv .venv
pip install -r requirements.txt
python main.py
```

Isi `DISCORD_GUILD_ID` dengan ID server uji supaya slash command langsung muncul.

## Deploy ke VPS (Docker Compose)

```bash
git clone https://github.com/dapakyuu/bot_stellar.git && cd bot_stellar
cp .env.example .env && nano .env
mkdir -p cookies
docker compose up -d --build
docker compose logs -f stellar
```

Update: `git pull && docker compose up -d --build`.

## YouTube di VPS: cookies dan alternatifnya

IP datacenter (termasuk Hostinger) sering mendapat pesan *"Sign in to confirm you're not a bot"*. Urutan solusi yang disarankan:

1. **PO Token provider (sudah aktif, tanpa cookies).** `docker-compose.yml` menjalankan container `bgutil-ytdlp-pot-provider`, dan plugin yt-dlp-nya terpasang di image. yt-dlp memakai token ini otomatis. Ini menyelesaikan sebagian besar blokir tanpa akun.
2. **Cookies (bila masih diblokir).** Pakai akun Google **cadangan**, bukan akun utama, karena akun bisa kena pembatasan. Di browser jendela private, login ke YouTube, ekspor `cookies.txt` (format Netscape) dengan extension seperti *Get cookies.txt LOCALLY*, lalu tutup jendela tanpa logout. Unggah ke `cookies/cookies.txt` di VPS dan isi `.env`:
   ```env
   YTDL_COOKIES=/app/cookies/cookies.txt
   ```
   Cookies bisa kedaluwarsa dan perlu diekspor ulang sesekali.
3. **Proxy residensial / Cloudflare WARP.** Mengalihkan koneksi keluar ke IP non-datacenter. Efektif, tetapi butuh layanan tambahan.

## Variabel lingkungan

Lihat [.env.example](.env.example). Yang wajib hanya `DISCORD_TOKEN`.
