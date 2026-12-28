# Stellar

Bot Discord musik dan karaoke. Memutar lagu dan playlist YouTube atau Spotify, menyimpan playlist sendiri, punya media player dengan tombol, serta panel lirik + romaji Jepang yang mengikuti lagu (karaoke). Setiap perintah tersedia sebagai slash command `/perintah` dan perintah chat `st.perintah`.

## Fitur

- **Musik YouTube**: judul, URL video, URL playlist (dimuat dalam hitungan detik), pencarian 10 hasil, autoplay lagu terkait dari YouTube Mix.
- **Link Spotify**: lagu, album, dan playlist publik (maksimal 100 lagu per link, batas halaman embed Spotify). Audio Spotify dilindungi DRM, jadi tiap lagu diputar dari video YouTube yang paling cocok judul, artis, dan durasinya. Tidak perlu API key.
- **Playlist tersimpan**: simpan playlist per pengguna (maksimal 25 playlist, 200 lagu per playlist) dari link YouTube/Spotify, dari antrean sekarang, atau lagu per lagu. Tombol ❤️ di player menyimpan lagu ke playlist *Favorit*. Data disimpan di SQLite `data/stellar.db`.
- **Media player**: kartu gambar dengan cover, warna aksen dari cover, progress bar yang diperbarui berkala, dan tombol ⏮ ⏯ ⏭ ⏹ 🔀 🔁 🔉 🔊 ♾ 🎤 📜 ➕ serta pilihan filter audio. Tombol tetap berfungsi setelah bot restart.
- **Kontrol lengkap**: seek, maju/mundur, replay, previous, loop lagu/antrean, volume 0–150%, filter (bass boost, nightcore, vaporwave, 8D, karaoke/kurangi vokal), atur antrean (remove, move, shuffle, clear, skipto).
- **Lirik & karaoke** (fitur extension Stellar + sumber tambahan): Smart Search mencari ke semua sumber sekaligus, yaitu LRCLIB, [syncedlyrics](https://github.com/moehmeni/syncedlyrics) (Musixmatch, NetEase), [Megalobiz](https://megalobiz.com/developers), [Better Lyrics](https://docs.betterlyrics.org/) (+ Kugou), YouTube Music ([ytmusicapi](https://ytmusicapi.readthedocs.io/)), Genius ([LyricsGenius](https://github.com/johnwmillr/LyricsGenius)), subtitle video YouTube (cara [YouTube-to-Synced-Lyrics](https://github.com/SharnavM/YouTube-to-Synced-Lyrics), lewat yt-dlp), dan MusicBrainz. Semua hasil masuk satu dropdown, paling atas yang paling mirip judul, artis, dan durasi lagu. Pencarian manual punya pilihan sumber di atas dropdown hasil. Juga ada tanda SYNC, karaoke ON/OFF, offset ±0.5 detik, romaji di bawah baris Jepang, lirik plain dan instrumental, otomatis mencari ulang saat lagu berganti.
- **Baca manga, manhwa, dan manhua di Discord** dengan pilihan sumber dan bahasa. Strip panjang dipotong otomatis dan posisi baca tersimpan per pengguna serta sumber. Untuk judul yang diikuti di MangaDex, Stellar memeriksa chapter baru setiap 30 menit.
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
| `playlist` · `playlist play <nama> [acak]` · `playlist show <nama>` | Lihat dan putar playlist tersimpan |
| `playlist create <nama> [link]` · `playlist save <nama>` · `playlist add <nama> [lagu]` | Buat dan isi playlist |
| `playlist remove <nama> <no>` · `playlist rename <nama> <baru>` · `playlist delete <nama>` | Kelola playlist |
| `lyrics [judul]` | Panel lirik + romaji (lagu saat ini atau cari judul) |
| `karaoke` | Panel karaoke yang berjalan mengikuti lagu |
| `manga read <judul>` · `manhwa <judul>` · `manhua <judul>` | Cari di MangaDex, lalu pilih sumber dan bahasa dari menu hasil atau detail judul. |
| `manga nhentai <kueri>` | Cari judul lalu pilih galeri, atau masukkan kode maupun tautan untuk langsung membaca di chat kanal 18+. |
| `manga kode <kode>` | Tampilkan halaman pertama galeri nHentai di kanal 18+ dari kode angka, misalnya `706958`. |
| `manga search <sumber> <judul>` | Pilih `komiku`, `shinigami`, `mangabuddy`, `mangapill`, `mangafire`, atau `weebcentral`, lalu pilih judul dan chapter untuk membaca di Discord. |
| `manga continue` · `manga follow [judul]` | Lanjut baca, ikuti chapter baru |
| `anime <judul> [dewasa]` · `animesong <judul>` | Info AniList serta daftar lagu OP/ED dan tautan AnimeThemes |
| `animequiz` · `mangaquiz [cover / karakter]` · `quizscore` | Kuis potongan lagu OP/ED (di voice channel, atau MP3 bila kamu di luar voice), sampul, dan karakter dengan skor per server |
| `airing [hari / minggu]` · `animeremind [aktif / mati / daftar] [judul]` | Jadwal WIB serta daftar pengingat dengan judul, kanal, dan menu untuk berhenti mengikuti |
| `bacaan <ingin / sedang / selesai> [judul]` | Daftar bacaan pribadi dari katalog MangaDex |
| `sauce <gambar>` | Cari adegan anime lewat trace.moe dari lampiran JPEG, PNG, atau WebP hingga 5 MB |
| `rekomendasi <anime / manga> <judul>` · `peringkat <anime / manga> [dewasa]` | Rekomendasi dan peringkat dari AniList |
| `gacha` · `koleksi` · `anilist [username]` | Kartu karakter harian, koleksi, dan profil publik AniList |
| `help` | Daftar perintah |

**nHentai** hanya tersedia di kanal Discord bertanda 18+ dan thread di dalamnya. Semua anggota yang bisa melihat kanal tersebut bisa melihat hasil pencarian dan halaman bacaan. Hanya peminta yang bisa memilih galeri dan membalik halaman dengan ◀️ dan ▶️. Tombol berhenti bekerja setelah 15 menit tanpa aktivitas. Gunakan `/manga continue` di kanal 18+ untuk melanjutkan dari halaman terakhir. Bot perlu izin **Attach Files** untuk mengirim gambar.

Untuk mengaktifkan perintah nHentai di instalasi Docker, jalankan `docker compose up -d --build stellar`. Untuk instalasi lokal, pasang `requirements.txt` di virtual environment bot.

### Pilihan sumber bacaan

Gunakan `/manga read Black Clover` untuk memilih sumber dari menu, atau `st.manga search komiku Black Clover` untuk langsung mencari di Komiku. Pilih judul, lalu tekan **Mulai Baca** atau pilih nomor chapter. Gunakan `/manga continue` untuk melanjutkan. Hasil `/manga search` dan pilihan sumber tambahan hanya terlihat oleh peminta.

| Sumber | Bahasa | Ketersediaan |
|---|---|---|
| [MangaDex](https://api.mangadex.org/docs/) | Indonesia, Inggris | Menyediakan notifikasi chapter. Beberapa judul berlisensi hanya memiliki tautan resmi. |
| [Komiku](https://komiku.to/) | Indonesia | Cari dengan ejaan Latin. Untuk seri panjang, daftar bisa hanya memuat chapter pertama dan sejumlah chapter terbaru. Tombol chapter mengikuti tautan sebelumnya dan berikutnya saat membaca. |
| Shinigami | Indonesia | Stellar mengakses `api.shinigami.io` langsung lewat `aiohttp`. Jika akses pencarian atau detail ditolak, atau daftar chapter kosong, Stellar menawarkan hasil Komiku. |
| MangaBuddy | Inggris | Pilih judul untuk membuka daftar chapter. |
| [MangaPill](https://mangapill.com/) | Inggris | Gunakan `st.manga search mangapill Black Clover`. Jika akses pencarian atau detail ditolak, atau daftar chapter kosong, Stellar menawarkan hasil MangaBuddy. Stellar membatasi genre *Ecchi* ke kanal 18+. |
| [Weeb Central](https://weebcentral.com/) | Inggris | Gunakan `st.manga search weebcentral Black Clover`. Bot memeriksa penanda dewasa dan genre di halaman setiap judul. |
| [MangaFire](https://mangafire.to/) | Inggris | Gunakan `st.manga search mangafire Black Clover`. Pilih salah satu dari maksimal empat hasil. Menu menampilkan chapter awal dan terbaru. Tekan **Cari chapter** untuk nomor lain, termasuk pecahan seperti `12.5`. |

MangaFire memuat halaman lewat JavaScript sehingga pencariannya bisa lebih lambat. Jika MangaFire atau Weeb Central menolak pencarian atau detail, atau daftar chapter kosong, Stellar menawarkan hasil MangaPill. Riwayat menyimpan sumber yang benar-benar dibaca.

Untuk instalasi lokal, setelah memasang `requirements.txt`, jalankan `python -m playwright install --only-shell chromium` untuk MangaFire. Jika memakai Chrome yang sudah terpasang, atur `MANGAFIRE_CHANNEL=chrome`. Docker Compose menjalankan Chromium terpisah di layanan `manga-browser` tanpa port publik atau akses ke folder bot.

Pilih sumber lain dari menu jika gambar atau chapter tidak tersedia. Hasil alternatif mencantumkan sumber sebenarnya dan perlu dipilih lagi agar tidak membuka judul yang salah. MangaDex hanya menampilkan rating *safe* dan *suggestive*. Sumber lain yang mendukung rating dewasa hanya bisa menampilkannya di kanal bertanda 18+. Riwayat bacaan 18+ hanya tampil di kanal 18+.

Kolom judul di `/anime`, `/animesong`, dan `/animeremind` menawarkan saran berdasarkan katalog AniList. Di kanal 18+, hasil AniList dapat mencakup judul dewasa. Pilih `dewasa: true` di `/anime` atau `/peringkat` untuk hasil khusus dewasa. Perintah `/sauce` mengirim gambar terlampir ke trace.moe dan menampilkan judul, episode, waktu adegan, dan tingkat kemiripan.

## Struktur proyek

```
main.py                    entry point
stellar/
  bot.py                   kelas bot: player per server, media player, panel lirik, voice
  config.py · checks.py    pengaturan .env dan pengecekan perintah
  playlists.py             penyimpanan playlist per pengguna (SQLite)
  cogs/                    perintah (slash + st.): playback, queue, playlists, lyrics, manga, general
  music/                   player.py (YouTube, antrean, filter) · ui.py (kartu dan tombol)
                           spotify.py (baca link Spotify, dicocokkan ke YouTube)
  manga/                   mangadex.py (API) · images.py (potong strip) · store.py (progres, ikuti)
                           ui.py (hasil cari, halaman judul, pembaca)
  lyrics/                  client.py (Smart Search) · matching.py (pembersihan judul, skor)
                           models.py · ui.py (panel karaoke)
    sources/               lrclib · synced · megalobiz · betterlyrics · ytmusic · genius
                           captions · musicbrainz
```

Perintah baru cukup ditambahkan ke salah satu cog sebagai `@commands.hybrid_command`, maka otomatis tersedia sebagai `/perintah` dan `st.perintah`.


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

Untuk menguji Shinigami, MangaPill, Weeb Central, dan MangaFire dari jaringan VPS setelah rebuild, jalankan `docker compose exec -T stellar python -m stellar.manga.check`. Pemeriksaan ini mencari *Black Clover*, memuat daftar chapter, dan memeriksa satu gambar per sumber tanpa memakai sumber cadangan, mengirim pesan Discord, atau mengubah riwayat baca.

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
