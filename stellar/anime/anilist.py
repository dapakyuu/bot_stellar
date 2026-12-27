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

    async def search(self, name: str, kind: str = "ANIME", adult: bool | None = False,
                     *, media_id: int | None = None) -> dict | None:
        data = await self.query(
            "query($name:String, $id:Int, $kind:MediaType!, $adult:Boolean) { Page(page:1, perPage:8) {"
            f" media(search:$name, id:$id, type:$kind, isAdult:$adult, sort:SEARCH_MATCH) {{ {MEDIA} }}"
            "} }", name=None if media_id else name.strip()[:200], id=media_id, kind=kind, adult=adult)
        return next((item for item in data["Page"]["media"]
                     if adult is None or item.get("isAdult") is adult), None)

    async def suggestions(self, name: str, adult: bool | None) -> list[dict]:
        data = await self.query("""
            query($name:String!, $adult:Boolean) {
                Page(page:1, perPage:10) {
                    media(search:$name, type:ANIME, isAdult:$adult, sort:SEARCH_MATCH) {
                        id isAdult title { english romaji native } startDate { year } format
                    }
                }
            }
            """, name=name[:100], adult=adult)
        return [item for item in data["Page"]["media"] if adult is None or item.get("isAdult") is adult]

    async def reminder_titles(self, ids: list[int], adult: bool) -> dict[int, str]:
        data = await self.query("""
            query($ids:[Int!]!, $adult:Boolean) {
                Page(page:1, perPage:25) {
                    media(id_in:$ids, type:ANIME, isAdult:$adult) { id isAdult title { english romaji native } }
                }
            }
            """, ids=ids, adult=None if adult else False)
        return {item["id"]: title(item) for item in data["Page"]["media"] if visible(item, adult)}

    async def schedule(self, start: int, end: int, adult: bool, *, media_id: int | None = None) -> list[dict]:
        data = await self.query("""
            query($start:Int!, $end:Int!, $id:Int) {
                Page(page:1, perPage:50) {
                    airingSchedules(airingAt_greater:$start, airingAt_lesser:$end, mediaId:$id, sort:TIME) {
                        id episode airingAt media { id isAdult title { english romaji } }
                    }
                }
            }
            """, start=start - 1, end=end, id=media_id)
        return [row for row in data["Page"]["airingSchedules"] if visible(row.get("media") or {}, adult)]

    async def ranked(self, kind: str, adult: bool | None) -> list[dict]:
        data = await self.query(
            "query($kind:MediaType!, $adult:Boolean) { Page(page:1, perPage:12) {"
            f" media(type:$kind, isAdult:$adult, sort:SCORE_DESC) {{ {MEDIA} }}"
            "} }", kind=kind, adult=adult)
        return [item for item in data["Page"]["media"] if visible(item, adult is not False)]

    async def recommendations(self, media_id: int, adult: bool) -> list[dict]:
        data = await self.query("""
            query($id:Int!) { Media(id:$id) { recommendations(page:1, perPage:20, sort:RATING_DESC) {
                nodes { mediaRecommendation { id type isAdult title { english romaji } averageScore } }
            } } }
            """, id=media_id)
        return [item for row in data["Media"]["recommendations"]["nodes"]
                if (item := row.get("mediaRecommendation")) and visible(item, adult)]

    async def pool(self, page: int, kind: str) -> list[dict]:
        data = await self.query("""
            query($page:Int!, $kind:MediaType!) {
                Page(page:$page, perPage:20) {
                    media(type:$kind, isAdult:false, sort:POPULARITY_DESC) {
                        id isAdult title { english romaji native } synonyms coverImage { large }
                        characters(page:1, perPage:3, sort:ROLE) {
                            nodes { id name { full native } image { large } }
                        }
                    }
                }
            }
            """, page=page, kind=kind)
        return [item for item in data["Page"]["media"] if visible(item, False)]

    async def user(self, username: str) -> dict | None:
        payload = await self.http.request("POST", "https://graphql.anilist.co", missing_ok=True, json={
            "query": "query($name:String!) { User(name:$name) { id name } }",
            "variables": {"name": username[:50]},
        })
        if payload is None:
            return None
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise ServiceError("AniList gagal memuat profil publik.")
        return data.get("User")
