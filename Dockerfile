# donghua-dl downloader image: CURRENT yt-dlp (+ EJS challenge solver) + deno JS runtime + ffmpeg.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/root

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Unpinned on purpose: YouTube breaks old yt-dlp quickly. The [default] extra pulls yt-dlp-ejs
# (the JS solver scripts); the `deno` wheel ships the deno runtime binary yt-dlp calls.
# Rebuild with `docker compose build --no-cache downloader` to refresh.
RUN pip install --no-cache-dir -U "yt-dlp[default,curl-cffi]" deno \
 && yt-dlp --version && deno --version

COPY container/worker.py /app/worker.py
COPY donghua /app/donghua

WORKDIR /work
ENTRYPOINT ["python", "/app/worker.py"]
