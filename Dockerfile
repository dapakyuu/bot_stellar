FROM denoland/deno:bin-2.3.0 AS deno

FROM python:3.12-slim

# ffmpeg for audio, Noto CJK so the player card can draw Japanese titles.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# yt-dlp uses Deno (when on PATH) to solve YouTube's JavaScript challenges.
COPY --from=deno /deno /usr/local/bin/deno

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -U -r requirements.txt
COPY bot.py music.py lyrics.py lyrics_ui.py ui.py ./

ENV PYTHONUNBUFFERED=1
CMD ["python", "bot.py"]
