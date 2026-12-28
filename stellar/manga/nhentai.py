"""nHentai v2. A gallery is a single chapter in the Discord reader."""
import re
from dataclasses import dataclass, field

from ..http import JsonService, ServiceError
from .mangadex import Chapter, MangaError
from .web import WebChapter, WebManga, WebSource

API = "https://nhentai.net/api/v2"
CDN = "https://i1.nhentai.net"
# Search only returns tag IDs. The full gallery is checked again by name before reading.
BLOCKED_IDS = {19440, 32341}  # lolicon, shotacon
PAGE = re.compile(r"galleries/([0-9]+)/([0-9]+)\.(?:jpg|jpeg|png|webp|gif|avif)")


@dataclass
class Gallery(WebManga):
    files: list[str] = field(default_factory=list)


class NHentai(WebSource):
    PREFIX = "nhentai:"
    NAME = "nHentai"
    LANG = "und"  # original gallery, no language selector
    REFERER = "https://nhentai.net/"
    ID = re.compile(r"[1-9][0-9]{0,11}")

    def __init__(self, session) -> None:
        super().__init__(session)
        self.http = JsonService(session, self.NAME, spacing=6.1)

    @property
    def headers(self) -> dict[str, str]:
        return {"User-Agent": "StellarBot/1.0 (https://github.com/dapakyuu/bot_stellar)", "Referer": self.REFERER}

    async def _data(self, path: str, **kwargs) -> dict:
        try:
            data = await self.http.request("GET", API + path, headers=self.headers, missing_ok=True, **kwargs)
        except ServiceError as exc:
            raise MangaError(str(exc)) from exc
        if data is None:
            raise MangaError("Galeri nHentai tidak ditemukan.")
        if not isinstance(data, dict):
            raise MangaError("Format respons nHentai berubah.")
        return data

    async def search_galleries(self, query: str) -> list[tuple[int, str]]:
        data = await self._data("/search", params={"query": query + " -tag:lolicon -tag:shotacon", "page": "1"})
        if not isinstance(data.get("result"), list):
            raise MangaError("Format hasil pencarian nHentai berubah.")
        rows = []
        for item in data["result"]:
            if not isinstance(item, dict) or item.get("blacklisted"):
                continue
            code = item.get("id")
            tags = item.get("tag_ids")
            if type(code) is not int or not self.ID.fullmatch(str(code)):
                continue
            if not isinstance(tags, list) or not tags or any(type(t) is not int or t in BLOCKED_IDS for t in tags):
                continue
            name = item.get("english_title") or item.get("japanese_title")
            rows.append((code, name if isinstance(name, str) and name.strip() else "Tanpa judul"))
            if len(rows) == 10:
                break
        return rows

    async def _load_manga(self, key: str) -> tuple[Gallery, str, set[str]]:
        data = await self._data(f"/galleries/{key}")
        tags, title, pages = data.get("tags"), data.get("title"), data.get("pages")
        if data.get("id") != int(key) or not isinstance(title, dict) or data.get("blacklisted"):
            raise MangaError("Galeri nHentai ini tidak tersedia.")
        if not isinstance(tags, list) or not tags or any(
                not isinstance(t, dict) or not isinstance(t.get("name"), str) or not t["name"].strip()
                or type(t.get("id")) is not int or t["id"] in BLOCKED_IDS for t in tags):
            raise MangaError("Galeri ini tidak bisa dibuka di Stellar.")
        names = {t["name"].strip().casefold() for t in tags}
        if not isinstance(pages, list) or not pages or len(pages) != data.get("num_pages"):
            raise MangaError("Daftar halaman nHentai tidak lengkap.")
        files = []
        for number, page in enumerate(pages, 1):
            match = PAGE.fullmatch(str(page.get("path"))) if isinstance(page, dict) else None
            if (not match or match[1] != str(data.get("media_id")) or match[2] != str(number)
                    or page.get("number") != number):
                raise MangaError("Format halaman nHentai berubah.")
            files.append(f"{CDN}/{match[0]}")
        name = title.get("pretty") or title.get("english") or title.get("japanese")
        gallery = Gallery(id=self.PREFIX + key, title=name if isinstance(name, str) and name else "Tanpa judul",
                          kind="galeri", source_name=self.NAME, link=f"{self.REFERER}g/{key}/", files=files)
        return gallery, "pornographic", names

    async def _load_chapters(self, key: str) -> list[Chapter]:
        return [WebChapter(id=self.PREFIX + key, number="", title="", volume="", group="", readable_at="",
                           link=f"{self.REFERER}g/{key}/")]

    async def _load_pages(self, chapter_id: str) -> list[str]:
        # Page URLs belong to a gallery already checked by WebSource.manga, including its tags.
        _, gallery = self._titles.get(self._key(chapter_id), (0, None))
        if not isinstance(gallery, Gallery):
            raise MangaError("Buka kembali galeri nHentai ini untuk memuat halamannya.")
        return gallery.files
