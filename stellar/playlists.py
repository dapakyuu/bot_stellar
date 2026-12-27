"""Saved playlists, stored per user in SQLite (data/stellar.db by default).

A playlist keeps its tracks (not the source link), so songs can be added and
removed one by one, and it plays the same in every server.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from dataclasses import dataclass, field

from .music.player import Track

DB_PATH = os.getenv("DATABASE_PATH", os.path.join("data", "stellar.db"))
MAX_PLAYLISTS = 25       # per user; also Discord's autocomplete limit
MAX_TRACKS = 200         # per playlist
MAX_NAME = 50
FAVORITES = "Favorit"    # filled by the ❤️ button on the player


class PlaylistError(Exception):
    """A message for the user: why the change was refused."""


@dataclass
class Playlist:
    owner_id: int
    name: str
    tracks: list[dict] = field(default_factory=list)

    @property
    def duration(self) -> int:
        return sum(t.get("duration") or 0 for t in self.tracks)


class PlaylistStore:
    """Every call runs in a worker thread; the lock keeps writes in order."""

    def __init__(self, path: str = DB_PATH) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("""CREATE TABLE IF NOT EXISTS playlists (
            owner_id INTEGER NOT NULL,
            name TEXT NOT NULL COLLATE NOCASE,
            tracks TEXT NOT NULL DEFAULT '[]',
            updated_at REAL NOT NULL,
            PRIMARY KEY (owner_id, name))""")
        self._db.commit()
        self._lock = asyncio.Lock()

    def close(self) -> None:
        self._db.close()

    async def _run(self, fn, *args):
        async with self._lock:
            return await asyncio.to_thread(fn, *args)

    # ---------------------------------------------------------- sync helpers (worker thread)
    def _get(self, owner_id: int, name: str) -> Playlist | None:
        row = self._db.execute("SELECT name, tracks FROM playlists WHERE owner_id = ? AND name = ?",
                               (owner_id, name.strip())).fetchone()
        return Playlist(owner_id, row[0], json.loads(row[1])) if row else None

    def _list(self, owner_id: int) -> list[Playlist]:
        rows = self._db.execute("SELECT name, tracks FROM playlists WHERE owner_id = ? ORDER BY name",
                                (owner_id,)).fetchall()
        return [Playlist(owner_id, name, json.loads(tracks)) for name, tracks in rows]

    def _write(self, playlist: Playlist) -> None:
        self._db.execute(
            "INSERT INTO playlists (owner_id, name, tracks, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (owner_id, name) DO UPDATE SET tracks = excluded.tracks, updated_at = excluded.updated_at",
            (playlist.owner_id, playlist.name, json.dumps(playlist.tracks), time.time()))
        self._db.commit()

    def _create(self, owner_id: int, name: str, tracks: list[Track]) -> Playlist:
        name = validate_name(name)
        if self._get(owner_id, name):
            raise PlaylistError(f"Kamu sudah punya playlist bernama **{name}**.")
        count = self._db.execute("SELECT COUNT(*) FROM playlists WHERE owner_id = ?", (owner_id,)).fetchone()[0]
        if count >= MAX_PLAYLISTS:
            raise PlaylistError(f"Kamu sudah punya {MAX_PLAYLISTS} playlist (batas maksimum).")
        playlist = Playlist(owner_id, name, [t.to_dict() for t in tracks[:MAX_TRACKS]])
        self._write(playlist)
        return playlist

    def _add(self, owner_id: int, name: str, tracks: list[Track], create: bool, unique: bool
             ) -> tuple[Playlist, int]:
        playlist = self._get(owner_id, name)
        if not playlist:
            if not create:
                raise PlaylistError(f"Playlist **{name.strip()[:MAX_NAME]}** tidak ditemukan.")
            playlist = self._create(owner_id, name, [])
        space = MAX_TRACKS - len(playlist.tracks)
        if space <= 0:
            raise PlaylistError(f"Playlist **{playlist.name}** sudah penuh ({MAX_TRACKS} lagu).")
        seen = {key for t in playlist.tracks for key in _keys(t)}
        added = []
        for track in tracks:
            data = track.to_dict()
            keys = _keys(data)
            if unique and keys & seen:
                continue
            seen |= keys
            added.append(data)
            if len(added) >= space:
                break
        playlist.tracks.extend(added)
        self._write(playlist)
        return playlist, len(added)

    def _remove(self, owner_id: int, name: str, position: int) -> dict:
        playlist = self._require(owner_id, name)
        if not 1 <= position <= len(playlist.tracks):
            raise PlaylistError(f"Nomor **{position}** tidak ada di playlist (isi {len(playlist.tracks)} lagu).")
        removed = playlist.tracks.pop(position - 1)
        self._write(playlist)
        return removed

    def _rename(self, owner_id: int, name: str, new_name: str) -> Playlist:
        playlist = self._require(owner_id, name)
        new_name = validate_name(new_name)
        other = self._get(owner_id, new_name)
        if other and other.name.lower() != playlist.name.lower():
            raise PlaylistError(f"Kamu sudah punya playlist bernama **{new_name}**.")
        self._db.execute("UPDATE playlists SET name = ?, updated_at = ? WHERE owner_id = ? AND name = ?",
                         (new_name, time.time(), owner_id, playlist.name))
        self._db.commit()
        playlist.name = new_name
        return playlist

    def _delete(self, owner_id: int, name: str) -> bool:
        cursor = self._db.execute("DELETE FROM playlists WHERE owner_id = ? AND name = ?", (owner_id, name.strip()))
        self._db.commit()
        return cursor.rowcount > 0

    def _require(self, owner_id: int, name: str) -> Playlist:
        playlist = self._get(owner_id, name)
        if not playlist:
            raise PlaylistError(f"Playlist **{name.strip()[:MAX_NAME]}** tidak ditemukan.")
        return playlist

    # ---------------------------------------------------------- async API
    async def get(self, owner_id: int, name: str) -> Playlist | None:
        return await self._run(self._get, owner_id, name)

    async def require(self, owner_id: int, name: str) -> Playlist:
        return await self._run(self._require, owner_id, name)

    async def list(self, owner_id: int) -> list[Playlist]:
        return await self._run(self._list, owner_id)

    async def create(self, owner_id: int, name: str, tracks: list[Track]) -> Playlist:
        return await self._run(self._create, owner_id, name, tracks)

    async def add(self, owner_id: int, name: str, tracks: list[Track], create: bool = False,
                  unique: bool = False) -> tuple[Playlist, int]:
        """Append tracks; with unique=True songs already in the playlist are skipped."""
        return await self._run(self._add, owner_id, name, tracks, create, unique)

    async def remove(self, owner_id: int, name: str, position: int) -> dict:
        return await self._run(self._remove, owner_id, name, position)

    async def rename(self, owner_id: int, name: str, new_name: str) -> Playlist:
        return await self._run(self._rename, owner_id, name, new_name)

    async def delete(self, owner_id: int, name: str) -> bool:
        return await self._run(self._delete, owner_id, name)


def _keys(track: dict) -> set[str]:
    """Ways to recognise the same song: its URL, video id, or Spotify artist + title."""
    keys = {track.get("url") or "", track.get("video_id") or ""}
    if track.get("spotify"):
        keys.add(f"{track.get('artist', '').lower()}|{track.get('song', '').lower()}")
    keys.discard("")
    return keys


def validate_name(name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise PlaylistError("Nama playlist tidak boleh kosong.")
    if len(name) > MAX_NAME:
        raise PlaylistError(f"Nama playlist maksimal {MAX_NAME} karakter.")
    return name
