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
