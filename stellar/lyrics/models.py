"""Lyric data types, LRC parsing and romaji."""
from __future__ import annotations

import re
from dataclasses import dataclass

import cutlet

# Sources shown first in the result dropdown (the user's priority).
# Sources that return lyrics without their own song metadata: the name shown is
# our search query, so only the lyric length can be checked against the song.
UNVERIFIED_SOURCES = ("Musixmatch", "NetEase", "Better Lyrics", "Kugou")
# Given a small priority bonus when scores tie (syncedlyrics and LRCLIB).
PRIMARY_SOURCES = ("LRCLIB", "Musixmatch", "NetEase", "Megalobiz")


class LyricsError(Exception):
    pass


@dataclass
class LyricResult:
    track_name: str
    artist_name: str = ""
    album_name: str = ""
    duration: float = 0
    instrumental: bool = False
    plain: str = ""
    synced: str = ""
    source: str = "LRCLIB"
    url: str = ""               # page to link back to, when the source asks for it
    score: float = 0.0          # match confidence against the playing song, 0-100

    @property
    def has_synced(self) -> bool:
        return bool(self.synced.strip())

    @property
    def primary(self) -> bool:
        return self.source in PRIMARY_SOURCES

    def key(self) -> str:
        """Same song from the same source; album releases with identical lyrics collapse."""
        # album_name is part of the key for subtitles: "CC ja" and "CC en" are different lyrics.
        album = self.album_name if self.source == "YouTube CC" else ""
        text = re.sub(r"\W+", "", f"{self.track_name}|{self.artist_name}|{album}".casefold())
        kind = "s" if self.has_synced else "i" if self.instrumental else "p"
        return f"{self.source}|{text}|{round(self.duration / 3)}|{kind}"


@dataclass
class LyricLine:
    time: float
    text: str
    romaji: str = ""


def merge_unique(target: list[LyricResult], results: list[LyricResult]) -> None:
    keys = {item.key(): i for i, item in enumerate(target)}
    for item in results:
        i = keys.get(item.key())
        if i is None:
            keys[item.key()] = len(target)
            target.append(item)
        elif len(item.synced) > len(target[i].synced):
            target[i] = item  # keep the fuller copy


def num(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------- romaji

# MeCab + UniDic reads words in context (君 -> kimi, particles は/へ/を -> wa/e/o).
_cutlet = cutlet.Cutlet()
_cutlet.use_foreign_spelling = False
_cutlet.add_exception("私", "watashi")  # UniDic prefers the formal "watakushi"
_cutlet.add_exception("を", "o")
_JAPANESE = re.compile(r"[぀-ヿ㐀-鿿ｦ-ﾟ]")


def romanize(text: str) -> str:
    """Hepburn romaji for Japanese lines only."""
    if not text or not _JAPANESE.search(text):
        return ""
    return re.sub(r"\s+", " ", _cutlet.romaji(text)).strip()


# ---------------------------------------------------------------- LRC

_LRC_TAG = re.compile(r"\[(\d{1,2}):(\d{2})(?::(\d{2}))?(?:[.:](\d{1,3}))?\]")


def parse_lrc(lrc: str) -> list[LyricLine]:
    result: list[LyricLine] = []
    for line in (lrc or "").splitlines():
        if not line.strip():
            continue
        matches = list(_LRC_TAG.finditer(line))
        if not matches:
            continue
        text = re.sub(r"\[[^\]]+\]", "", line)
        text = re.sub(r"<\d{1,2}:\d{2}(?:[.:]\d{1,3})?>", "", text).strip()  # word-level tags
        for m in matches:
            if m.group(3) is not None:
                hours, minutes, seconds = int(m.group(1)), int(m.group(2)), int(m.group(3))
            else:
                hours, minutes, seconds = 0, int(m.group(1)), int(m.group(2))
            fraction = 0.0
            if m.group(4) is not None:
                frac = m.group(4)
                fraction = int(frac) / (10 ** len(frac))
            result.append(LyricLine(hours * 3600 + minutes * 60 + seconds + fraction, text))
    result.sort(key=lambda item: item.time)
    return result


def lrc_length(lrc: str) -> float:
    """Time of the last synced line, a lower bound for the song length."""
    lines = parse_lrc(lrc)
    return lines[-1].time if lines else 0.0
