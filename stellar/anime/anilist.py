"""AniList catalogue and airing schedule."""
from __future__ import annotations

from ..http import JsonService, ServiceError

MEDIA = """
    id type isAdult title { romaji english native }
    siteUrl coverImage { large } averageScore status(version: 2) episodes
    genres description(asHtml: false)
    studios(isMain: true) { nodes { name } }
"""


def title(media: dict) -> str:
    titles = media.get("title") or {}
    return titles.get("english") or titles.get("romaji") or titles.get("native") or "Tanpa judul"


def visible(media: dict, adult: bool) -> bool:
    return adult or media.get("isAdult") is False


class AniList:
    def __init__(self, session) -> None:
        self.http = JsonService(session, "AniList")

    async def query(self, query: str, **variables) -> dict:
        payload = await self.http.request("POST", "https://graphql.anilist.co",
                                          json={"query": query, "variables": variables})
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise ServiceError("AniList tidak dapat memproses pencarian.")
        return data

    async def search(self, name: str, kind: str = "ANIME", adult: bool | None = False) -> dict | None:
        data = await self.query(
            "query($name:String!, $kind:MediaType!, $adult:Boolean) { Page(page:1, perPage:8) {"
            f" media(search:$name, type:$kind, isAdult:$adult, sort:SEARCH_MATCH) {{ {MEDIA} }}"
            "} }", name=name.strip()[:200], kind=kind, adult=adult)
        return next((item for item in data["Page"]["media"]
                     if adult is None or item.get("isAdult") is adult), None)
