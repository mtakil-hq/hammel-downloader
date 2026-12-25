# --- PO Token provider (bgutil) build stage ---
# The pip plugin alone does nothing: it needs this server running on
# 127.0.0.1:4416. Plugin and server versions must match (2.0.2).
FROM node:22-slim AS pot
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --single-branch --branch 2.0.2 \
      https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git /opt/pot-src \
    && cd /opt/pot-src/server && npm ci && npx tsc && npm prune --omit=dev

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# ffmpeg لدمج الصوت والفيديو واستخراج MP3
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Node: runs the PO-token server and is yt-dlp's JS runtime
COPY --from=pot /usr/local/bin/node /usr/local/bin/node
COPY --from=pot /opt/pot-src/server /opt/pot

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .
COPY static ./static

RUN useradd -m appuser && chown -R appuser:appuser /app /opt/pot
USER appuser

EXPOSE 8000

# PO-token server on localhost only (unauthenticated, never expose it),
# then the app. If the token server dies, the app still serves other platforms.
CMD ["sh", "-c", "node /opt/pot/build/main.js & exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
