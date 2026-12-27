"""YouTube extraction and per-guild playback."""
from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import shlex
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Deque, Optional, Protocol

import discord
import yt_dlp

log = logging.getLogger("stellar.music")

FFMPEG_PATH = os.getenv("FFMPEG_PATH", "ffmpeg")
MAX_QUEUE = int(os.getenv("MAX_QUEUE_SIZE", "200"))
DEFAULT_VOLUME = int(os.getenv("DEFAULT_VOLUME", "80"))
IDLE_TIMEOUT = int(os.getenv("IDLE_TIMEOUT", "300"))
STREAM_TTL = 3 * 3600  # YouTube stream URLs expire after about 6 hours.
# Track.url prefix for a song known only by name (e.g. from Spotify): it is
# matched to a YouTube video right before it plays.
PENDING = "match:"

YTDL_BASE = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "default_search": "ytsearch1",
    "source_address": "0.0.0.0",
    "socket_timeout": 15,
    "retries": 3,
    "extractor_retries": 2,
}

# name -> (ffmpeg -af chain, playback speed factor used for the position clock)
FILTERS: dict[str, tuple[str, float]] = {
    "off": ("", 1.0),
    "bassboost": ("bass=g=8:f=110,dynaudnorm=f=200", 1.0),
    "nightcore": ("aresample=48000,asetrate=60000,aresample=48000", 1.25),
    "vaporwave": ("aresample=48000,asetrate=38400,aresample=48000", 0.8),
    "karaoke": ("pan=stereo|c0=c0-c1|c1=c1-c0", 1.0),
    "8d": ("apulsator=hz=0.08", 1.0),
}
FILTER_LABELS = {
    "off": "Normal", "bassboost": "Bass Boost", "nightcore": "Nightcore",
    "vaporwave": "Vaporwave", "karaoke": "Karaoke (vokal dikurangi)", "8d": "8D Audio",
}


def ytdl_options(**extra) -> dict:
    """Base options plus optional cookies and PO-token provider from .env."""
    opts = {**YTDL_BASE, **extra}
    cookies = os.getenv("YTDL_COOKIES", "")
    if cookies and os.path.isfile(cookies):
        opts["cookiefile"] = cookies
    pot_url = os.getenv("POT_PROVIDER_URL", "")
    if pot_url:
        opts["extractor_args"] = {"youtubepot-bgutilhttp": {"base_url": [pot_url]}}
    return opts


def fmt_time(seconds: Optional[float]) -> str:
    if seconds is None:
        return "LIVE"
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


@dataclass
class Track:
    url: str
    title: str
    duration: Optional[int] = None
    uploader: str = "Unknown"
    thumbnail: Optional[str] = None
    video_id: Optional[str] = None
    requester: str = ""
    requester_id: int = 0
    song: str = ""      # YouTube Music metadata, used by lyric Smart Search
    artist: str = ""
    captions: Optional[dict] = None   # uploader subtitles {lang: json3 url}, for lyrics
    stream_url: str = ""
    stream_expires: float = 0.0
    stream_headers: str = ""  # ffmpeg -headers value from yt-dlp
    spotify: bool = False     # metadata from Spotify: keep it over YouTube's

    SAVED = ("url", "title", "duration", "uploader", "thumbnail", "video_id", "song", "artist", "spotify")

    def to_dict(self) -> dict:
        return {key: getattr(self, key) for key in self.SAVED}

    @classmethod
    def from_dict(cls, data: dict, requester: str = "", requester_id: int = 0) -> "Track":
        return cls(**{k: data[k] for k in cls.SAVED if k in data}, requester=requester, requester_id=requester_id)


_YT_ID = re.compile(r"^[\w-]{11}$")


def track_from_entry(entry: dict, requester: str = "", requester_id: int = 0) -> Optional[Track]:
    title = entry.get("title") or ""
    if title in ("[Private video]", "[Deleted video]") or not title:
        return None
    vid = entry.get("id") if _YT_ID.match(str(entry.get("id") or "")) else None
    url = entry.get("webpage_url") or entry.get("url") or ""
    if not url.startswith("http"):
        if not vid:
            return None
        url = f"https://www.youtube.com/watch?v={vid}"
    thumb = entry.get("thumbnail")
    if not thumb and entry.get("thumbnails"):
        thumb = entry["thumbnails"][-1].get("url")
    if vid:
        thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if not thumb else thumb
    duration = entry.get("duration")
    return Track(url=url, title=title, duration=int(duration) if duration else None,
                 uploader=entry.get("uploader") or entry.get("channel") or "Unknown",
                 thumbnail=thumb, video_id=vid, requester=requester, requester_id=requester_id)


async def extract_tracks(query: str, limit: int, requester: str = "", requester_id: int = 0
                         ) -> tuple[Optional[str], list[Track]]:
    """Resolve a URL, playlist or search quickly with flat extraction.

    Returns (playlist title or None, tracks). Stream URLs are resolved later,
    right before each track plays, so long playlists load in seconds.
    """
    def run():
        opts = ytdl_options(extract_flat="in_playlist", noplaylist=False, playlistend=limit)
        with yt_dlp.YoutubeDL(opts) as ydl:
            return ydl.extract_info(query, download=False)

    data = await asyncio.to_thread(run)
    if not data:
        return None, []
    entries = data.get("entries")
    is_url = query.startswith(("http://", "https://"))
    if entries is None:
        track = track_from_entry(data, requester, requester_id)
        return None, [track] if track else []
    tracks = [t for e in entries if e and (t := track_from_entry(e, requester, requester_id))]
    return (data.get("title") if is_url else None), tracks[:limit]


async def search_tracks(query: str, count: int = 5) -> list[Track]:
    _, tracks = await extract_tracks(f"ytsearch{count}:{query}", count)
    return tracks


async def match_candidates(track: Track) -> list[Track]:
    """YouTube videos for a PENDING track, best first: results whose length is
    within 15 s of the original, then the rest in search order."""
    query = track.url.removeprefix(PENDING)
    _, found = await extract_tracks(f"ytsearch5:{query} audio", 5)
    if not found:
        raise RuntimeError("Lagu ini tidak ditemukan di YouTube.")
    def close(t: Track) -> bool:
        return bool(track.duration and t.duration and abs(t.duration - track.duration) <= 15)
    return [t for t in found if close(t)] + [t for t in found if not close(t)]


async def resolve_stream(track: Track) -> str:
    if track.stream_url and time.time() < track.stream_expires:
        return track.stream_url

    def run(url: str):
        with yt_dlp.YoutubeDL(ytdl_options(noplaylist=True)) as ydl:
            info = ydl.extract_info(url, download=False)
            if info.get("entries"):
                info = next(e for e in info["entries"] if e)
            # Cookies (from YTDL_COOKIES) are not in http_headers; ffmpeg needs them too.
            info["_cookie_header"] = ydl.cookiejar.get_cookie_header(info["url"])
            return info

    if track.url.startswith(PENDING):
        # Try the next match when one is age- or region-restricted; the track
        # keeps its PENDING url until a video actually works.
        candidates, data, error = await match_candidates(track), None, None
        for candidate in candidates[:3]:
            try:
                data = await asyncio.to_thread(run, candidate.url)
            except Exception as exc:  # yt-dlp raises many error types
                error = exc
                continue
            track.url = candidate.url
            break
        if data is None:
            raise error or RuntimeError("Lagu ini tidak ditemukan di YouTube.")
    else:
        data = await asyncio.to_thread(run, track.url)
    if not track.spotify:
        track.title = data.get("title") or track.title
        track.uploader = data.get("uploader") or data.get("channel") or track.uploader
        track.song = data.get("track") or track.song
        track.artist = data.get("artist") or data.get("creator") or track.artist
    track.duration = int(data["duration"]) if data.get("duration") else track.duration
    track.thumbnail = data.get("thumbnail") or track.thumbnail
    track.video_id = data.get("id") if _YT_ID.match(str(data.get("id") or "")) else track.video_id
    captions = {lang: fmt["url"] for lang, fmts in (data.get("subtitles") or {}).items()
                if lang != "live_chat" for fmt in fmts if fmt.get("ext") == "json3" and fmt.get("url")}
    original = (data.get("language") or "").split("-")[0]
    # The video's own language first: other subtitle tracks are usually translations.
    track.captions = dict(sorted(captions.items(), key=lambda kv: kv[0].split("-")[0] != original))
    track.stream_url = data["url"]
    # The stream URL only works with the headers yt-dlp used (User-Agent of the
    # chosen client); without them YouTube answers 403.
    headers = dict(data.get("http_headers") or {})
    if data.get("_cookie_header"):
        headers["Cookie"] = data["_cookie_header"]
    track.stream_headers = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
    log.info("Stream headers for %s: %s", track.video_id or track.url, ", ".join(headers))
    track.stream_expires = time.time() + STREAM_TTL
    return track.stream_url


class LoopMode(str, Enum):
    OFF = "off"
    TRACK = "track"
    QUEUE = "queue"


LOOP_LABELS = {LoopMode.OFF: "Mati", LoopMode.TRACK: "Lagu ini", LoopMode.QUEUE: "Semua antrean"}


class TrackedAudio(discord.PCMVolumeTransformer):
    """Volume control plus an exact playback clock: one read() is 20 ms of audio.

    Counting frames means pause, seek and filters never desync karaoke.
    """
    def __init__(self, original: discord.AudioSource, volume: float, start: float, speed: float) -> None:
        super().__init__(original, volume=volume)
        self.frames = 0
        self.start = start
        self.speed = speed

    def read(self) -> bytes:
        data = super().read()
        if data:
            self.frames += 1
        return data

    @property
    def position(self) -> float:
        return self.start + self.frames * 0.02 * self.speed


class PlayerHooks(Protocol):
    async def on_track_start(self, player: "GuildPlayer", restarted: bool) -> None: ...
    async def on_queue_end(self, player: "GuildPlayer") -> None: ...
    async def on_track_error(self, player: "GuildPlayer", track: Track, error: Exception) -> None: ...
    async def on_idle_leave(self, player: "GuildPlayer") -> None: ...


class GuildPlayer:
    def __init__(self, guild: discord.Guild, hooks: PlayerHooks) -> None:
        self.guild = guild
        self.hooks = hooks
        self.loop = asyncio.get_running_loop()
        self.queue: Deque[Track] = deque()
        self.history: Deque[Track] = deque(maxlen=50)
        self.current: Optional[Track] = None
        self.source: Optional[TrackedAudio] = None
        self.volume = DEFAULT_VOLUME / 100
        self.loop_mode = LoopMode.OFF
        self.autoplay = False
        self.filter = "off"
        self.text_channel: Optional[discord.abc.Messageable] = None
        self.panel_message: Optional[discord.Message] = None
        self.accent = 0x5865F2
        self.lock = asyncio.Lock()
        self._generation = 0
        self._skip_loop = False
        self._idle_task: Optional[asyncio.Task] = None
        self._playing_on: Optional[discord.VoiceClient] = None  # voice client of the current track

    # ---------------------------------------------------------- state
    @property
    def voice(self) -> Optional[discord.VoiceClient]:
        return self.guild.voice_client  # type: ignore[return-value]

    @property
    def position(self) -> float:
        return self.source.position if self.source else 0.0

    @property
    def is_paused(self) -> bool:
        return bool(self.voice and self.voice.is_paused())

    @property
    def is_active(self) -> bool:
        voice = self.voice
        return bool(voice and (voice.is_playing() or voice.is_paused()))

    # ---------------------------------------------------------- playback
    async def play_next(self) -> None:
        async with self.lock:
            voice = self.voice
            if self.current and not self.is_active and voice is not self._playing_on:
                # The voice client was replaced (network drop), so the old track's
                # `after` callback never comes: drop it so the queue can move on.
                # A track that just ended normally keeps the same client and is
                # left to `_on_track_end`.
                self._generation += 1
                self._skip_loop = False
                self.history.append(self.current)
                self.current, self.source = None, None
            if not voice or not voice.is_connected() or self.current or self.is_active:
                return
            while self.queue:
                if not self.voice or not self.voice.is_connected():
                    return
                if await self._start(self.queue.popleft()):
                    return
        self.schedule_idle()
        await self.hooks.on_queue_end(self)

    async def _start(self, track: Track, seek: float = 0.0) -> bool:
        """Start a track; caller holds the lock. Returns False when it fails."""
        if self._has_listeners():
            self.cancel_idle()
        started_generation = self._generation
        try:
            stream = await resolve_stream(track)
        except Exception as exc:  # yt-dlp raises many error types
            log.warning("Could not resolve %s: %s", track.url, exc)
            await self.hooks.on_track_error(self, track, exc)
            return False
        if self._generation != started_generation:
            return False  # stopped or replaced while resolving
        voice = self.voice
        if not voice or not voice.is_connected():
            return False
        chain, speed = FILTERS.get(self.filter, FILTERS["off"])
        before = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
        if track.stream_headers:
            before += f" -headers {shlex.quote(track.stream_headers)}"
        if seek > 0:
            before += f" -ss {seek:.2f}"
        options = "-vn" + (f' -af "{chain}"' if chain else "")
        audio = discord.FFmpegPCMAudio(stream, executable=FFMPEG_PATH, before_options=before, options=options)
        source = TrackedAudio(audio, self.volume, seek, speed)
        # Bump the generation before stopping, so the old track's `after`
        # callback is ignored instead of advancing the queue.
        self._generation += 1
        generation = self._generation
        if voice.is_playing() or voice.is_paused():
            voice.stop()
        self.current, self.source = track, source
        self._playing_on = voice
        voice.play(source, after=lambda error: self._after(generation, error))
        await self.hooks.on_track_start(self, seek > 0)
        return True

    def _after(self, generation: int, error: Optional[Exception]) -> None:
        if error:
            log.warning("Playback error: %s", error)
        if generation == self._generation:
            asyncio.run_coroutine_threadsafe(self._on_track_end(generation), self.loop)

    async def _on_track_end(self, generation: int) -> None:
        if generation != self._generation:
            return  # a seek/previous/stop already replaced this track
        finished, source = self.current, self.source
        self.current, self.source = None, None
        if finished and source and source.frames < 50 and source.start == 0:
            # ffmpeg ended within a second: the stream failed, so never loop it.
            finished.stream_expires = 0
            self._skip_loop = False
            await self.hooks.on_track_error(self, finished, RuntimeError("Stream gagal dibuka."))
            await self.play_next()
            return
        if finished:
            if self.loop_mode is LoopMode.TRACK and not self._skip_loop:
                self.queue.appendleft(finished)
            else:
                self.history.append(finished)
                if self.loop_mode is LoopMode.QUEUE:
                    self.queue.append(finished)
        self._skip_loop = False
        if not self.queue and self.autoplay and finished:
            await self._autoplay(finished)
        await self.play_next()

    async def _autoplay(self, seed: Track) -> None:
        if not seed.video_id:
            return
        mix = f"https://www.youtube.com/watch?v={seed.video_id}&list=RD{seed.video_id}"
        try:
            _, tracks = await extract_tracks(mix, 15, "Autoplay")
        except Exception as exc:
            log.info("Autoplay failed: %s", exc)
            return
        seen = {t.video_id for t in self.history} | {seed.video_id}
        for track in tracks:
            if track.video_id not in seen:
                self.queue.append(track)
                return

    # ---------------------------------------------------------- controls
    def skip(self) -> bool:
        voice = self.voice
        if not voice or not self.is_active:
            return False
        self._skip_loop = True
        voice.stop()
        return True

    def skip_to(self, index: int) -> Optional[Track]:
        """Jump to queue position `index` (1-based)."""
        if not 1 <= index <= len(self.queue):
            return None
        for _ in range(index - 1):
            self.queue.popleft()
        target = self.queue[0]
        if not self.skip():
            asyncio.create_task(self.play_next())
        return target

    async def previous(self) -> Optional[Track]:
        if not self.history:
            return None
        async with self.lock:
            prev, current = self.history[-1], self.current
            if not await self._start(prev):
                return None
            self.history.pop()
            if current:
                self.queue.appendleft(current)
        return prev

    async def seek(self, seconds: float) -> bool:
        async with self.lock:
            track = self.current
            if not track:
                return False
            if track.duration:
                seconds = min(seconds, track.duration - 1)
            return await self._start(track, max(0.0, seconds))

    async def set_filter(self, name: str) -> None:
        self.filter = name
        if self.current:
            await self.seek(self.position)

    def set_volume(self, percent: int) -> None:
        self.volume = max(0, min(percent, 150)) / 100
        if self.source:
            self.source.volume = self.volume

    def toggle_pause(self) -> Optional[bool]:
        """Return True when paused, False when resumed, None when idle."""
        voice = self.voice
        if not voice:
            return None
        if voice.is_playing():
            voice.pause()
            return True
        if voice.is_paused():
            voice.resume()
            return False
        return None

    def cycle_loop(self) -> LoopMode:
        order = [LoopMode.OFF, LoopMode.TRACK, LoopMode.QUEUE]
        self.loop_mode = order[(order.index(self.loop_mode) + 1) % 3]
        return self.loop_mode

    def shuffle(self) -> int:
        items = list(self.queue)
        random.shuffle(items)
        self.queue = deque(items)
        return len(items)

    def stop(self) -> None:
        self.queue.clear()
        self._generation += 1  # the stopped track must not advance anything
        self.current, self.source = None, None
        voice = self.voice
        if voice and (voice.is_playing() or voice.is_paused()):
            voice.stop()
        self.schedule_idle()

    # ---------------------------------------------------------- idle
    def schedule_idle(self, delay: int = IDLE_TIMEOUT) -> None:
        self.cancel_idle()
        self._idle_task = asyncio.create_task(self._idle(delay))

    def cancel_idle(self) -> None:
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
        self._idle_task = None

    async def _idle(self, delay: int) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        self._idle_task = None  # so cleanup below cannot cancel this task
        voice = self.voice
        if voice and voice.is_connected() and not (voice.is_playing() and self._has_listeners()):
            await self.hooks.on_idle_leave(self)

    def _has_listeners(self) -> bool:
        voice = self.voice
        return bool(voice and any(not m.bot for m in voice.channel.members))
