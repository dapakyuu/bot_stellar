"""Theme-song metadata and catalogue links from AnimeThemes."""
from __future__ import annotations

import re

from ..http import JsonService, ServiceError


class AnimeThemes:
    def __init__(self, session) -> None:
        self.http = JsonService(session, "AnimeThemes", spacing=1)

    async def themes(self, media_id: int) -> list[tuple[str, str, str]]:
        data = await self.http.request("POST", "https://rs.animethemes.moe/graphql",
                                       headers={"User-Agent": "StellarBot/1.0"}, json={
            "query": """
                query($id:Int!) {
                    filterAnimeByExternalSite(site:ANILIST, id:[$id]) {
                        slug themes { slug song {
                            title { romaji native }
                            staff { alias artist { name { main native } } }
                        } }
                    }
                }
            """,
            "variables": {"id": media_id},
        })
        if not data.get("data"):
            raise ServiceError("AnimeThemes tidak dapat memuat daftar lagu.")
        result = []
        for anime in data["data"].get("filterAnimeByExternalSite") or []:
            slug = anime.get("slug") or ""
            if not re.fullmatch(r"[a-z0-9_-]+", slug):
                continue
            for entry in anime.get("themes") or []:
                song = entry.get("song") or {}
                code = entry.get("slug") or ""
                titles = song.get("title") or {}
                name = titles.get("romaji") or titles.get("native")
                if not name or not re.fullmatch(r"(?:OP|ED)[A-Z0-9]*", code):
                    continue
                credits = []
                for staff in song.get("staff") or []:
                    names = staff["artist"]["name"]
                    artist = staff.get("alias") or names.get("main") or names.get("native")
                    if artist and artist not in credits:
                        credits.append(artist)
                label = f"{code} · {name}" + (f" · {', '.join(credits)}" if credits else "")
                result.append((label, name, f"https://animethemes.moe/anime/{slug}#{code}"))
        return result
