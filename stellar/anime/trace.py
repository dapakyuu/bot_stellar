"""Look up a user-provided anime screenshot."""
from __future__ import annotations

import asyncio
import io

import discord
from PIL import Image

from ..http import JsonService, ServiceError

MAX_BYTES = 5 * 1024 * 1024
FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}


def image_type(blob: bytes) -> str:
    try:
        with Image.open(io.BytesIO(blob)) as image:
            if image.format not in FORMATS or image.width * image.height > 16_000_000:
                raise ValueError
            image.verify()
            return FORMATS[image.format]
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ServiceError("Unggah gambar PNG, JPEG, atau WebP yang valid.") from exc


class Trace:
    def __init__(self, session) -> None:
        self.http = JsonService(session, "trace.moe", spacing=3)

    async def search(self, attachment: discord.Attachment) -> list[dict]:
        if not 0 < attachment.size <= MAX_BYTES or attachment.content_type not in FORMATS.values():
            raise ServiceError("Unggah gambar PNG, JPEG, atau WebP maksimal 5 MB.")
        try:
            blob = await asyncio.wait_for(attachment.read(), timeout=10)
        except (discord.HTTPException, TimeoutError) as exc:
            raise ServiceError("Lampiran gagal dibaca.") from exc
        if not 0 < len(blob) <= MAX_BYTES:
            raise ServiceError("Ukuran gambar melebihi 5 MB.")
        content_type = await asyncio.to_thread(image_type, blob)
        data = await self.http.request("POST", "https://api.trace.moe/search",
                                       params={"anilistInfo": ""}, data=blob,
                                       headers={"Content-Type": content_type})
        if data.get("error"):
            raise ServiceError("trace.moe gagal menganalisis gambar.")
        return data.get("result") or []
