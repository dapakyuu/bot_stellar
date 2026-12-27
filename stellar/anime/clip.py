"""Cuts a short piece of an anime song from YouTube for the quiz."""
from __future__ import annotations

import asyncio
import logging
import random
import subprocess

from ..music.player import FFMPEG_PATH, PENDING, Track, match_candidates, resolve_stream

log = logging.getLogger("stellar.anime")

CLIP_SECONDS = 25
MIN_SECONDS = 10
SONG_LENGTH = range(60, 421)            # skips shorts, compilations and livestreams
BYTES_PER_SECOND = 48000 * 2 * 2        # 48 kHz, stereo, 16 bit: what Discord plays


def _key(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


async def make_clip(song: str, query: str) -> bytes | None:
    """Raw audio of a random part of the song, or None when no video works.

    The piece is cut completely before the quiz starts, so a video that YouTube
    refuses (403, age limit) only means trying the next one."""
    try:
        found = await match_candidates(Track(url=PENDING + query, title=song))
    except Exception as exc:        # yt-dlp raises many error types
        log.info("No video for %r: %s", query, exc)
        return None
    found = [t for t in found if t.duration in SONG_LENGTH]
    found.sort(key=lambda t: _key(song) not in _key(t.title))    # videos naming the song first
    for track in found[:3]:
        try:
            clip = await asyncio.to_thread(_cut, await resolve_stream(track), track)
        except Exception as exc:
            # Only the type: the message can hold the signed stream address and cookies.
            log.info("Could not cut %s: %s", track.url, type(exc).__name__)
            continue
        if len(clip) >= MIN_SECONDS * BYTES_PER_SECOND:
            return clip
        log.info("Could not cut %s: only %s bytes", track.url, len(clip))
    return None


async def to_mp3(clip: bytes) -> bytes | None:
    """The same clip as an MP3 without any title tags, for players outside a voice channel."""
    command = [FFMPEG_PATH, "-nostdin", "-v", "error", "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0",
               "-map_metadata", "-1", "-c:a", "libmp3lame", "-b:a", "128k", "-f", "mp3", "pipe:1"]
    try:
        done = await asyncio.to_thread(subprocess.run, command, input=clip, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        log.info("Could not encode the clip: %s", type(exc).__name__)
        return None
    return done.stdout if done.returncode == 0 and done.stdout else None


def _cut(stream: str, track: Track) -> bytes:
    start = random.uniform(0, min(75, max(0, (track.duration or 0) - CLIP_SECONDS - 5)))
    command = [FFMPEG_PATH, "-nostdin", "-v", "error"]
    if track.stream_headers:
        command += ["-headers", track.stream_headers]
    command += ["-ss", f"{start:.1f}", "-i", stream, "-t", str(CLIP_SECONDS), "-vn",
                "-af", f"afade=t=in:d=0.5,afade=t=out:st={CLIP_SECONDS - 2}:d=2",
                "-f", "s16le", "-ar", "48000", "-ac", "2", "pipe:1"]
    return subprocess.run(command, capture_output=True, timeout=30).stdout
