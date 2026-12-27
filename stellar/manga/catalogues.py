"""Alternate manga catalogue searches. Reading takes place on the source site."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from ..http import JsonService, ServiceError

SOURCES = {"comick": "Comick", "comix": "Comix"}
SAFE_RATINGS = {"safe", "suggestive"}
COMICK_HEADERS = {"User-Agent": "StellarBot/1.0 (https://github.com/dapakyuu/bot_stellar)"}


@dataclass(frozen=True)
class CatalogHit:
    title: str
    url: str
    language_found: bool | None = None


class Catalogues:
    def __init__(self, session) -> None:
        self.comick = JsonService(session, "Comick")
        self.comix = JsonService(session, "Comix")
        self.comix_url = os.getenv("COMIX_API_URL", "").strip().rstrip("/")

    async def search(self, source: str, query: str, adult: bool, kind: str | None = None,
                     lang: str | None = None) -> list[CatalogHit]:
        params = {"q": query[:200], "limit": "12"}
        if source == "comick":
            items = await self.comick.request("GET", "https://api.comick.dev/v1.0/search",
                                              params={**params, "type": "comic"}, headers=COMICK_HEADERS)
            if not isinstance(items, list):
                raise ServiceError("Format respons Comick berubah.")
            rows = []
            for item in items:
                slug = item.get("slug", "")
                if item.get("media_type") != "manga" or not re.fullmatch(r"[\w-]{1,180}", slug, re.ASCII):
                    continue
                if not adult and item.get("content_rating") not in SAFE_RATINGS:
                    continue
                if kind and item.get("country") not in {
                    "manga": {"jp"}, "manhwa": {"kr"}, "manhua": {"cn", "hk", "tw"}
                }[kind]:
                    continue
                if item.get("title"):
                    rows.append((item["title"], f"https://comick.dev/comic/{slug}", item.get("hid")))
            if lang:
                checked = []
                catalogue_available = True
                for name, url, hid in rows[:5]:
                    found = None
                    if catalogue_available and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", hid or ""):
                        try:
                            data = await self.comick.request(
                                "GET", f"https://api.comick.dev/v1.0/comic/{hid}/chapters",
                                params={"lang": lang, "limit": "1"}, headers=COMICK_HEADERS)
                            chapters = data.get("chapters") if isinstance(data, dict) else None
                            if isinstance(chapters, list):
                                found = any(chapter.get("lang") == lang for chapter in chapters)
                        except ServiceError:
                            catalogue_available = False
                    checked.append(CatalogHit(name, url, found))
                return checked
            return [CatalogHit(name, url) for name, url, _ in rows]
        if not self.comix_url:
            raise ServiceError("Admin belum mengatur COMIX_API_URL untuk bot ini.")
        params["sfw"] = "false" if adult else "true"
        if kind:
            params["type"] = kind
        data = await self.comix.request("GET", f"{self.comix_url}/api/manga/search", params=params)
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise ServiceError("Format respons Comix berubah.")
        return [CatalogHit(item["title"], f"https://comix.li/title/{item['id']}") for item in data["results"]
                if item.get("title") and re.fullmatch(r"[\w-]{1,180}", item.get("id") or "", re.ASCII)][:12]
