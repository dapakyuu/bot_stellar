"""Cuts tall manhwa/manhua strips into pieces that are readable in Discord."""
from __future__ import annotations

import io

from PIL import Image, ImageDraw

PIECE = 1.5         # target height of a piece, relative to its width
TALL = 1.8          # pages taller than this are cut
MAX_WIDTH = 1280


def split(data: bytes) -> list[bytes]:
    """One page as JPEG pieces, top to bottom. Normal pages stay whole."""
    with Image.open(io.BytesIO(data)) as source:
        width, height = source.size
        if height <= TALL * width and source.format == "JPEG" and width <= MAX_WIDTH:
            return [data]
        image = source.convert("RGB")
    if width > MAX_WIDTH:
        image = image.resize((MAX_WIDTH, max(1, round(height * MAX_WIDTH / width))))
        width, height = image.size
    cuts = [0]
    if height > TALL * width:
        pieces = -(-height // int(PIECE * width))
        grey = image.convert("L")
        reach = int(height / pieces * 0.2)
        cuts += [_quiet_row(grey, height * n // pieces, reach) for n in range(1, pieces)]
    cuts.append(height)
    out = []
    for top, bottom in zip(cuts, cuts[1:]):
        buffer = io.BytesIO()
        image.crop((0, top, width, bottom)).save(buffer, "JPEG", quality=88)
        out.append(buffer.getvalue())
    return out


def placeholder(text: str) -> bytes:
    image = Image.new("RGB", (800, 300), "#2B2D31")
    ImageDraw.Draw(image).text((400, 150), text, fill="white", anchor="mm", font_size=32)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG")
    return buffer.getvalue()


def _quiet_row(grey: Image.Image, middle: int, reach: int) -> int:
    """The plainest row near `middle`, so cuts avoid text and faces."""
    top = middle - reach
    band = grey.crop((0, top, grey.width, middle + reach)).resize((64, reach * 2), Image.Resampling.BOX)
    pixels = band.tobytes()
    best = min(range(reach * 2), key=lambda y: (
        (max(row := pixels[y * 64:y * 64 + 64]) - min(row)) // 8, abs(y - reach)))
    return top + best
