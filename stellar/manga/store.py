"""Reading progress and followed titles per user, in the same SQLite file as the playlists."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from ..playlists import DB_PATH
from .mangadex import Chapter, Manga, MangaError

MAX_FOLLOWS = 25    # per user; also the size of a Discord menu
MAX_HISTORY = 25


@dataclass
class Progress:
    manga_id: str
    title: str
    lang: str
    chapter_id: str
    number: str
    page: int       # 0-based
    adult_only: bool = False


@dataclass
class Follow:
    user_id: int
    manga_id: str
    title: str
    lang: str
    channel_id: int
    since: str      # chapters readable after this moment are new


class MangaStore:
    """Every call runs in a worker thread; the lock keeps writes in order."""

    def __init__(self, path: str = DB_PATH) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("""CREATE TABLE IF NOT EXISTS manga_progress (
            user_id INTEGER NOT NULL, manga_id TEXT NOT NULL, title TEXT NOT NULL, lang TEXT NOT NULL,
            chapter_id TEXT NOT NULL, number TEXT NOT NULL, page INTEGER NOT NULL, updated_at REAL NOT NULL,
            adult_only INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, manga_id))""")
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(manga_progress)")}
        if "adult_only" not in columns:
            self._db.execute("ALTER TABLE manga_progress ADD COLUMN adult_only INTEGER NOT NULL DEFAULT 0")
        self._db.execute("""CREATE TABLE IF NOT EXISTS manga_follows (
            user_id INTEGER NOT NULL, manga_id TEXT NOT NULL, title TEXT NOT NULL, lang TEXT NOT NULL,
            channel_id INTEGER NOT NULL, since TEXT NOT NULL,
            PRIMARY KEY (user_id, manga_id))""")
        self._db.commit()
        self._lock = asyncio.Lock()

    def close(self) -> None:
        self._db.close()

    async def _run(self, fn, *args):
        async with self._lock:
            return await asyncio.to_thread(fn, *args)

    # ---------------------------------------------------------- sync helpers (worker thread)
    def _save(self, user_id: int, manga: Manga, lang: str, chapter: Chapter, page: int) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO manga_progress "
            "(user_id, manga_id, title, lang, chapter_id, number, page, updated_at, adult_only) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, manga.id, manga.title, lang, chapter.id, chapter.number, page, time.time(), manga.adult_only))
        self._db.execute("DELETE FROM manga_progress WHERE user_id = ? AND manga_id NOT IN (SELECT manga_id FROM "
                         "manga_progress WHERE user_id = ? ORDER BY updated_at DESC LIMIT ?)",
                         (user_id, user_id, MAX_HISTORY))
        self._db.commit()

    def _history(self, user_id: int) -> list[Progress]:
        return [Progress(*row) for row in self._db.execute(
            "SELECT manga_id, title, lang, chapter_id, number, page, adult_only FROM manga_progress "
            "WHERE user_id = ? ORDER BY updated_at DESC", (user_id,))]

    def _follow(self, user_id: int, manga: Manga, lang: str, channel_id: int) -> None:
        count = self._db.execute("SELECT COUNT(*) FROM manga_follows WHERE user_id = ? AND manga_id != ?",
                                 (user_id, manga.id)).fetchone()[0]
        if count >= MAX_FOLLOWS:
            raise MangaError(f"Kamu sudah mengikuti {MAX_FOLLOWS} judul (batas maksimum).")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")   # same format as MangaDex
        self._db.execute("INSERT OR REPLACE INTO manga_follows VALUES (?, ?, ?, ?, ?, ?)",
                         (user_id, manga.id, manga.title, lang, channel_id, now))
        self._db.commit()

    def _unfollow(self, user_id: int, manga_id: str) -> None:
        self._db.execute("DELETE FROM manga_follows WHERE user_id = ? AND manga_id = ?", (user_id, manga_id))
        self._db.commit()

    def _follows(self, user_id: int | None) -> list[Follow]:
        where, args = ("WHERE user_id = ?", (user_id,)) if user_id is not None else ("", ())
        return [Follow(*row) for row in self._db.execute(
            f"SELECT user_id, manga_id, title, lang, channel_id, since FROM manga_follows {where} ORDER BY title", args)]

    def _seen(self, manga_id: str, lang: str, since: str) -> None:
        self._db.execute("UPDATE manga_follows SET since = ? WHERE manga_id = ? AND lang = ? AND since < ?",
                         (since, manga_id, lang, since))
        self._db.commit()

    # ---------------------------------------------------------- async API
    async def save(self, user_id: int, manga: Manga, lang: str, chapter: Chapter, page: int) -> None:
        await self._run(self._save, user_id, manga, lang, chapter, page)

    async def history(self, user_id: int) -> list[Progress]:
        return await self._run(self._history, user_id)

    async def follow(self, user_id: int, manga: Manga, lang: str, channel_id: int) -> None:
        await self._run(self._follow, user_id, manga, lang, channel_id)

    async def unfollow(self, user_id: int, manga_id: str) -> None:
        await self._run(self._unfollow, user_id, manga_id)

    async def follows(self, user_id: int | None = None) -> list[Follow]:
        """One user's followed titles, or everyone's."""
        return await self._run(self._follows, user_id)

    async def seen(self, manga_id: str, lang: str, since: str) -> None:
        await self._run(self._seen, manga_id, lang, since)
