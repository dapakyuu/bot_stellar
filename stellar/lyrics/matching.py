"""Turn a YouTube title into (title, artist) guesses and score lyric results.

Smart Search accuracy comes from here: decorations such as 【MV】, "Official
Video" or "feat." are removed, "Artist - Title" and 「Title」 patterns are
split, the channel name is used as the artist, and each result is scored on
title, artist and duration against the playing song.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Optional

from .models import UNVERIFIED_SOURCES, LyricResult, lrc_length

# Removed only inside brackets or after a separator, never from the song name itself.
_NOISE = re.compile(r"official|music\s*video|\bm/?v\b|\bpv\b|\baudio\b|lyrics?|visuali[sz]er|"
                    r"\b(?:hd|hq|4k)\b|歌ってみた|中文字幕|歌詞|\btopic\b|vevo|romaji|color\s*coded", re.I)
_BRACKETS = re.compile(r"【[^】]*】|\[[^\]]*\]|\([^)]*\)|（[^）]*）|〔[^〕]*〕")
_FEAT = re.compile(r"(?:\s|^)[(\[]?\s*\b(?:feat\.?|ft\.|featuring)(?=\s)[^)\]|/]*[)\]]?", re.I)
_QUOTED = re.compile(r"[「『]([^」』]+)[」』]")
_SEPARATORS = re.compile(r"\s+[-–—~|/]\s+|\s*[｜|／]\s*")
_CHANNEL_NOISE = re.compile(r"\s*(-\s*topic|vevo|official(\s*channel)?|channel|ch\.?|music|records?|"
                            r"チャンネル|公式)\s*$", re.I)


def clean_search_title(title: str) -> str:
    """Same cleaning the extension used before searching."""
    if not title:
        return ""
    patterns = [
        r"\s*[\|\-–—]\s*official\s*(music\s*)?(video|mv|audio).*$",
        r"\s*[\|\-–—]\s*official.*$",
        r"\s*[\|\-–—]\s*lyrics?.*$",
        r"\s*\(official.*?\)",
        r"\s*\[official.*?\]",
        r"\s*\(lyrics?.*?\)",
        r"\s*\[lyrics?.*?\]",
    ]
    for pattern in patterns:
        title = re.sub(pattern, "", title, flags=re.I)
    return title.strip()


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _strip_noise(text: str) -> str:
    text = _FEAT.sub(" ", text)
    text = _BRACKETS.sub(" ", text)  # 【MV】, (Official Video), [Lyrics] ...
    # Trailing " - Official Video" / " | Lyrics" style segments.
    text = re.sub(r"\s+[-–—|｜]\s+[^-–—|｜]*$",
                  lambda m: " " if _NOISE.search(m.group(0)) else m.group(0), text)
    # Decorations glued after a quoted title: YOASOBI「アイドル」Official Music Video
    text = re.sub(r"(?<=[」』])[^「『」』]*$", lambda m: " " if _NOISE.search(m.group(0)) else m.group(0), text)
    text = re.sub(r"[#＃]\S+", " ", text)  # hashtags
    return re.sub(r"\s+", " ", text).strip(" -–—~|/・:")


def clean_channel(name: str) -> str:
    name = (name or "").strip()
    for _ in range(2):
        name = _CHANNEL_NOISE.sub("", name).strip()
    return name


@dataclass(frozen=True)
class Query:
    title: str
    artist: str = ""

    @property
    def text(self) -> str:
        return f"{self.title} {self.artist}".strip()


def guess_queries(video_title: str, uploader: str = "", track: str = "", artist: str = "") -> list[Query]:
    """Ordered guesses, best first. `track`/`artist` are YouTube Music metadata when present."""
    guesses: list[Query] = []

    def add(title: str, who: str = "") -> None:
        title, who = title.strip(), who.strip()
        if title and Query(title, who) not in guesses:
            guesses.append(Query(title, who))

    if track:
        add(track, artist.split(",")[0] if artist else "")
    channel = clean_channel(uploader)
    quoted = _QUOTED.search(video_title or "")
    base = _strip_noise(video_title or "")
    parts = [p.strip() for p in _SEPARATORS.split(base) if p.strip()]

    if quoted:
        title = _strip_noise(quoted.group(1))
        outside = _strip_noise(video_title[:quoted.start()])  # artist usually precedes 「Title」
        add(title, outside or channel)
        add(title, channel)
    if len(parts) >= 2:
        first, second = parts[0], parts[1]
        slash = bool(re.search(r"\s[/／|｜]\s|[／｜]", base))
        if slash or (channel and normalize(channel) in normalize(second)):
            add(first, second)          # "Title / Artist" (common for Japanese uploads)
            add(second, first)
        else:
            add(second, first)          # "Artist - Title"
            add(first, second)
    add(base, channel if channel and normalize(channel) not in normalize(base) else "")
    add(clean_search_title(video_title or ""))
    return guesses[:5]


def _similar(a: str, b: str) -> float:
    a, b = normalize(a), normalize(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.85 + 0.15 * min(len(a), len(b)) / max(len(a), len(b))
    return SequenceMatcher(None, a, b).ratio()


def score(result: LyricResult, queries: list[Query], duration: Optional[float]) -> float:
    """0-100 confidence that a result is the playing song."""
    if result.source == "YouTube CC":
        return 75.0  # subtitles of the playing video itself
    if result.source in UNVERIFIED_SOURCES:
        value = 55.0
        length = lrc_length(result.synced)
        if duration and length:
            value += 5 if duration - 60 <= length <= duration else -20
        return value
    # Title and artist are judged as a pair per guess, so a swapped guess
    # ("Artist" as title) cannot match a different song by the same artist.
    value = 0.0
    for q in queries or [Query("")]:
        title = _similar(result.track_name, q.title)
        artist = _similar(result.artist_name, q.artist) if q.artist and result.artist_name else 0.5
        value = max(value, title * 55 + artist * 25)
    if duration and result.duration:
        diff = abs(result.duration - duration)
        value += 15 if diff <= 2 else 8 if diff <= 5 else -10 if diff <= 15 else -35
    if result.has_synced:
        value += 5
    if result.instrumental:
        value -= 10
    # Karaoke/instrumental/remix editions are a different track unless asked for.
    asked = " ".join(q.text for q in queries).casefold()
    for word in ("instrumental", "inst", "off vocal", "karaoke", "remix", "acoustic", "live"):
        pattern = rf"\b{re.escape(word)}\b"
        if re.search(pattern, result.track_name, re.I) and not re.search(pattern, asked):
            value -= 25
            break
    return max(0.0, min(100.0, value))


def rank(results: list[LyricResult], queries: list[Query], duration: Optional[float]) -> list[LyricResult]:
    """Most similar to the song first; ties prefer synced, then syncedlyrics/LRCLIB."""
    for item in results:
        item.score = score(item, queries, duration)
    return sorted(results, key=lambda r: (-round(r.score), not r.has_synced, not r.primary))


def best_index(results: list[LyricResult], duration: Optional[float] = None) -> int:
    """First confident synced result, else the first result."""
    for i, item in enumerate(results):
        if item.has_synced and item.score >= 60:
            return i
    for i, item in enumerate(results):
        if item.has_synced and duration and item.duration and abs(item.duration - duration) <= 4:
            return i
    for i, item in enumerate(results):  # any synced lyric beats a plain one
        if item.has_synced:
            return i
    return 0
