"""Test the container's access to reader sources without Discord or SQLite."""
import asyncio
import io

import aiohttp
from PIL import Image

from .mangadex import MangaError
from .mangafire import MangaFire
from .mangapill import MangaPill
from .shinigami import Shinigami
from .web import WebSource
from .weebcentral import WeebCentral


async def check(source: WebSource) -> bool:
    stage = "pencarian"
    try:
        hits = await source.search("Black Clover")
        hit = next((m for m in hits if m.title.casefold() == "black clover"), None)
        if not hit:
            raise MangaError("Judul uji tidak ditemukan.")
        stage = "detail judul"
        manga = await source.manga(hit.id)
        stage = "daftar chapter"
        chapters = await source.chapters(manga.id, source.LANG)
        if not chapters:
            raise MangaError("Tidak ada chapter.")
        stage = "daftar halaman"
        pages = await source.pages(chapters[0].id)
        stage = "gambar"
        data = await source.page(pages, 0)
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            print(f"{source.NAME} OK - {len(chapters)} chapter di menu - gambar {image.width}x{image.height}")
        return True
    except (MangaError, OSError, ValueError) as exc:
        print(f"{source.NAME} gagal pada tahap {stage} - {exc}")
        return False


async def main() -> int:
    async with aiohttp.ClientSession() as session:
        sources = (Shinigami, MangaPill, WeebCentral, MangaFire)
        results = await asyncio.gather(*(check(source(session)) for source in sources))
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
