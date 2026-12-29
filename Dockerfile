FROM denoland/deno:bin-2.3.0 AS deno

FROM python:3.12-slim-bookworm AS manga-browser
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
COPY requirements-browser.txt ./
# Playwright's bundled Node needs libatomic1, which the slim image lacks.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && pip install --no-cache-dir -r requirements-browser.txt \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home reader
USER reader
WORKDIR /home/reader
CMD ["python", "-m", "playwright", "run-server", "--host", "0.0.0.0", "--port", "3000", "--allowed-hosts", "manga-browser:3000", "--max-clients", "2"]

FROM python:3.12-slim

# ffmpeg for audio, Noto CJK so the player card can draw Japanese titles.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# yt-dlp uses Deno (when on PATH) to solve YouTube's JavaScript challenges.
COPY --from=deno /deno /usr/local/bin/deno

WORKDIR /app
COPY requirements.txt requirements-browser.txt ./
RUN pip install --no-cache-dir -U -r requirements.txt
COPY main.py ./
COPY stellar ./stellar

ENV PYTHONUNBUFFERED=1
CMD ["python", "main.py"]
