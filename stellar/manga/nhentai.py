"""Title search via the public nHentai v2 API."""
from ..http import JsonService, ServiceError


class NHentai:
    def __init__(self, session) -> None:
        self.http = JsonService(session, "nHentai", spacing=6.1)

    async def search(self, query: str) -> list[tuple[int, str]]:
        data = await self.http.request(
            "GET", "https://nhentai.net/api/v2/search", params={"query": query, "page": "1"},
            headers={"User-Agent": "StellarBot/1.0 (https://github.com/dapakyuu/bot_stellar)"})
        if not isinstance(data, dict) or not isinstance(data.get("result"), list):
            raise ServiceError("Format hasil pencarian nHentai berubah.")
        rows = []
        for item in data["result"][:10]:
            code = item.get("id")
            if type(code) is not int or code < 1:
                continue
            name = item.get("english_title") or item.get("japanese_title")
            rows.append((code, name or "Tanpa judul"))
        return rows
