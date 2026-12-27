"""User collections, reminder cursors, and quiz scores."""
from __future__ import annotations

import asyncio
import os
import sqlite3

from ..playlists import DB_PATH


class AnimeStore:
    def __init__(self, path: str = DB_PATH) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS quiz_scores (
                guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, points INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS anime_reminders (
                user_id INTEGER NOT NULL, media_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
                since INTEGER NOT NULL, adult INTEGER NOT NULL, PRIMARY KEY (user_id, media_id)
            );
            CREATE TABLE IF NOT EXISTS manga_reading_list (
                user_id INTEGER NOT NULL, manga_id TEXT NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL,
                PRIMARY KEY (user_id, manga_id)
            );
            CREATE TABLE IF NOT EXISTS anilist_profiles (
                user_id INTEGER PRIMARY KEY, anilist_id INTEGER NOT NULL, username TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS character_claims (
                user_id INTEGER NOT NULL, day TEXT NOT NULL, character_id INTEGER NOT NULL, name TEXT NOT NULL,
                PRIMARY KEY (user_id, day)
            );
        """)
        self.lock = asyncio.Lock()

    async def _run(self, sql: str, args: tuple):
        def execute():
            with self.db:
                cursor = self.db.execute(sql, args)
                return cursor.fetchall() if cursor.description else cursor.rowcount

        async with self.lock:
            worker = asyncio.create_task(asyncio.to_thread(execute))
            try:
                return await asyncio.shield(worker)
            except asyncio.CancelledError:
                await worker
                raise

    async def close(self) -> None:
        async with self.lock:
            await asyncio.to_thread(self.db.close)

    async def point(self, guild: int, user: int) -> None:
        await self._run("INSERT INTO quiz_scores VALUES (?, ?, 1) ON CONFLICT DO UPDATE SET points = points + 1",
                        (guild, user))

    async def scores(self, guild: int):
        return await self._run("SELECT user_id, points FROM quiz_scores WHERE guild_id = ? "
                               "ORDER BY points DESC, user_id LIMIT 10", (guild,))

    async def remind(self, user: int, media: int, channel: int, since: int, adult: bool) -> None:
        await self._run("INSERT INTO anime_reminders VALUES (?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET "
                        "channel_id = excluded.channel_id, adult = excluded.adult", (user, media, channel, since, adult))

    async def unremind(self, user: int, media: int, channel: int | None = None) -> bool:
        return bool(await self._run(
            "DELETE FROM anime_reminders WHERE user_id = ? AND media_id = ? AND (? IS NULL OR channel_id = ?)",
            (user, media, channel, channel)))

    async def reminders(self, user: int | None = None):
        if user is None:
            return await self._run("SELECT user_id, media_id, channel_id, since, adult FROM anime_reminders", ())
        return await self._run("SELECT media_id, channel_id FROM anime_reminders WHERE user_id = ?", (user,))

    async def claim_reminder(self, user: int, media: int, channel: int, when: int) -> bool:
        return bool(await self._run(
            "UPDATE anime_reminders SET since = ? WHERE user_id = ? AND media_id = ? AND channel_id = ? AND since < ?",
            (when, user, media, channel, when)))

    async def read_status(self, user: int, manga_id: str, title: str, status: str) -> None:
        await self._run("INSERT INTO manga_reading_list VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET "
                        "title = excluded.title, status = excluded.status", (user, manga_id, title, status))

    async def reading(self, user: int, status: str):
        return await self._run("SELECT manga_id, title FROM manga_reading_list WHERE user_id = ? AND status = ? "
                               "ORDER BY title COLLATE NOCASE", (user, status))

    async def profile(self, user: int, anilist_id: int | None = None, username: str = ""):
        if anilist_id is not None:
            await self._run("INSERT INTO anilist_profiles VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET "
                            "anilist_id = excluded.anilist_id, username = excluded.username",
                            (user, anilist_id, username))
        rows = await self._run("SELECT anilist_id, username FROM anilist_profiles WHERE user_id = ?", (user,))
        return rows[0] if rows else None

    async def claim_character(self, user: int, day: str, character: dict) -> bool:
        return bool(await self._run("INSERT OR IGNORE INTO character_claims VALUES (?, ?, ?, ?)",
                                    (user, day, character["id"], character["name"]["full"])))

    async def collection(self, user: int):
        return await self._run("SELECT character_id, name, COUNT(*) FROM character_claims WHERE user_id = ? "
                               "GROUP BY character_id ORDER BY MAX(day) DESC LIMIT 20", (user,))
